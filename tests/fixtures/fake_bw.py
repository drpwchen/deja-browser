# -*- coding: utf-8 -*-
"""A stand-in for the Bitwarden CLI. The vault is a JSON file (FAKE_BW_VAULT); every call is appended to
FAKE_BW_CALLS as {"args", "session", "stdin"} so tests can see what reached argv. FAKE_BW_FAIL = "edit"
makes that sub-command fail, printing a secret on stderr as a badly behaved CLI would.
FAKE_BW_CREATE changes `create item`: "late" = saved but no answer in time, "lost" = no answer and not saved,
"error-saved" = saved but reports an error, "changed" = saves another password. FAKE_BW_EDIT does the same for
`edit item`, and "no-history" = the replaced password is not kept, "drops" = a field gets lost (both only while the
password in the request is not the first one, so that an undo works), "drops-always". As the real CLI does, an edit
that changes the password moves the old one into the history and dates both. A folder with "readOnly": true
refuses new items and edits; `delete item` sets deletedDate (FAKE_BW_DELETE = "ignored": says ok, does nothing);
`sync` writes the folder flags to the data file, as the real CLI does.
main() can also be called in-process (in_process_run stands in for subprocess.run): starting an
interpreter per call is slow, so only a few tests do that."""
import base64
import datetime
import json
import os
import subprocess
import sys


class NoAnswer(Exception):
    pass


class Done(Exception):
    def __init__(self, rc, out="", err=""):
        self.rc, self.out, self.err = rc, out, err


def main(args, env, read_stdin):
    vault_path = env["FAKE_BW_VAULT"]
    with open(vault_path, encoding="utf-8") as f:
        v = json.load(f)
    stdin = None
    if args[0] in ("edit", "create", "move") and len(args) < (4 if args[0] != "create" else 3):
        stdin = read_stdin()
    with open(env["FAKE_BW_CALLS"], "a", encoding="utf-8") as f:
        f.write(json.dumps({"args": args, "session": bool(env.get("BW_SESSION")), "stdin": bool(stdin)}) + "\n")


    def save():
        with open(vault_path, "w", encoding="utf-8") as f:
            json.dump(v, f, ensure_ascii=False)


    def out(x):
        raise Done(0, x if isinstance(x, str) else json.dumps(x, ensure_ascii=False))


    def die(msg):
        raise Done(1, err=msg)


    fail = env.get("FAKE_BW_FAIL", "").split(":")      # "edit" or "edit:<id>"
    if fail[0] == args[0] and (len(fail) == 1 or fail[1] in args):
        die("boom, the password is " + v["items"][0]["login"]["password"])
    state = v.setdefault("state", "unauthenticated")
    if args[0] == "status":
        out({"status": state, "userEmail": "someone@example.test"})
    if args[0] == "login":
        if state != "unauthenticated":
            die("already logged in")
        if "--apikey" in args and (env.get("BW_CLIENTID"), env.get("BW_CLIENTSECRET")) != ("cid", "csec"):
            die("bad key")
        v["state"] = "locked" if "--apikey" in args else "unlocked"
        save()
        out("SESSION-KEY" if "--raw" in args else "ok")
    if state == "unauthenticated":
        die("You are not logged in.")
    if args[0] == "unlock":
        if "--passwordenv" in args and env.get(args[args.index("--passwordenv") + 1]) != "master-pw":
            die("Invalid master password.")
        v["state"] = "unlocked"
        save()
        out("SESSION-KEY")
    if args[0] in ("lock", "logout"):
        v["state"] = "locked" if args[0] == "lock" else "unauthenticated"
        save()
        out("ok")
    if state != "unlocked" or env.get("BW_SESSION") != "SESSION-KEY":
        die("Vault is locked.")
    if args[0] == "sync":
        flags = {c["id"]: {"readOnly": False, "hidePasswords": False, "manage": False, **c} for c in v.get("collections", [])}
        if not v.get("no_flags") and os.path.isdir(env.get("BITWARDENCLI_APPDATA_DIR", "")):
            with open(os.path.join(env["BITWARDENCLI_APPDATA_DIR"], "data.json"), "w", encoding="utf-8") as f:
                json.dump({"global_account_activeAccountId": "u-1", "user_u-1_collection_collections": flags}, f)
        out("Syncing complete.")
    if args[0] == "list":
        rows = v.get(args[1], [])
        out([i for i in rows if bool(i.get("deletedDate")) == ("--trash" in args)] if args[1] == "items" else rows)
    if args[:2] == ["get", "totp"]:
        seed = next(i for i in v["items"] if i["id"] == args[2])["login"].get("totp")
        out("123456") if seed else die("No TOTP available for this login.")
    if args[0] == "get":
        out(next(i for i in v["items"] if i["id"] == args[2]))
    if args[0] == "create" and args[1] == "folder":
        new = {"id": f"folder-{len(v['folders'])}", **json.loads(base64.b64decode(args[2] if len(args) > 2 else stdin))}
        v["folders"].append(new)
        save()
        out(new)
    if args[0] == "create" and args[1] == "item":
        new = json.loads(base64.b64decode(args[2] if len(args) > 2 else stdin))
        if any(c.get("readOnly") for c in v["collections"] if c["id"] in new["collectionIds"]):
            die("You do not have permissions to edit this. " + new["login"]["password"])
        how = env.get("FAKE_BW_CREATE", "")
        new.update(id=f"new-{len(v['items'])}", revisionDate="2026-06-01T00:00:00.000Z")
        if how == "changed":
            new["login"]["password"] = "Changed-by-cli-1"
        if how != "lost":
            v["items"].append(new)
            save()
        if how in ("late", "lost"):
            raise NoAnswer
        if how == "error-saved":
            die("connection reset")
        out(new)
    if args[0] == "edit" and args[1] == "item":
        new = json.loads(base64.b64decode(args[3] if len(args) > 3 else stdin))
        if env.get("FAKE_BW_DROPS") == new["id"]:          # a CLI that loses a field on edit
            new["login"]["totp"] = None
        was = next(i for i in v["items"] if i["id"] == args[2])
        if any(c.get("readOnly") for c in v["collections"] if c["id"] in (was.get("collectionIds") or [])):
            die("You do not have permission to edit this item. " + str(new["login"].get("password")))
        how = env.get("FAKE_BW_EDIT", "")
        v["clock"] = v.get("clock", 0) + 1
        now = (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(seconds=v["clock"])).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
        first = v.setdefault("first", {}).setdefault(args[2], was["login"].get("password"))
        undo = new["login"].get("password") == first
        history, old = list(was.get("passwordHistory") or []), was["login"].get("password")
        if how == "changed" and not undo:
            new["login"]["password"] = "Changed-by-cli-1"
        if old and old != new["login"].get("password"):
            new["login"]["passwordRevisionDate"] = now
            if how != "no-history" or undo:
                history.insert(0, {"lastUsedDate": now, "password": old})
        elif was["login"].get("passwordRevisionDate"):
            new["login"]["passwordRevisionDate"] = was["login"]["passwordRevisionDate"]
        if was.get("passwordHistory") is not None or history:
            new["passwordHistory"] = history[:5]
        if how == "drops-always" or (how == "drops" and not undo):
            new["notes"] = None
        if "revisionDate" in was:
            new["revisionDate"] = now
        if how != "lost":
            v["items"] = [new if i["id"] == args[2] else i for i in v["items"]]
            save()
        if how in ("late", "lost"):
            raise NoAnswer
        if how == "error-saved":
            die("connection reset")
        out(new)
    if args[0] == "delete" and args[1] == "item":       # to the trash, as the real CLI does without --permanent
        it = next(i for i in v["items"] if i["id"] == args[2])
        if "--permanent" in args or "-p" in args:
            v["items"].remove(it)
        elif env.get("FAKE_BW_DELETE") != "ignored":
            it["deletedDate"] = "2026-06-02T00:00:00.000Z"
        save()
        out("")
    if args[0] == "move":
        it = next(i for i in v["items"] if i["id"] == args[1])
        it["organizationId"] = args[2]
        it["collectionIds"] = json.loads(base64.b64decode(args[3] if len(args) > 3 else stdin))
        save()
        out(it)
    die("fake_bw: unknown " + args[0])


def in_process_run(argv, env=None, input=None, stdout=None, **kw):
    """subprocess.run for argv = [python, this file, *args]."""
    try:
        main(list(argv[2:]), env, lambda: (input or b"").decode("utf-8"))
    except Done as d:
        return subprocess.CompletedProcess(argv, d.rc, d.out.encode("utf-8"), None)
    except NoAnswer:
        raise subprocess.TimeoutExpired(argv, 90)


if __name__ == "__main__":
    try:
        main(sys.argv[1:], os.environ, sys.stdin.read)
    except Done as d:
        sys.stderr.write(d.err)
        sys.stdout.buffer.write(d.out.encode("utf-8"))
        sys.exit(d.rc)
