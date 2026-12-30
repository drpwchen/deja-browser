"""Stands in for Bitwarden's Agent Access CLI. FAKE_AAC = what it prints; FAKE_AAC_RC = how it exits; FAKE_AAC_ARGS = where it notes its arguments."""
import os
import sys

with open(os.environ["FAKE_AAC_ARGS"], "a", encoding="utf-8") as f:
    f.write(" ".join(sys.argv[1:]) + "\n")
print(os.environ.get("FAKE_AAC", ""))
print("status text with the password Zx9-fake-password", file=sys.stderr)
sys.exit(int(os.environ.get("FAKE_AAC_RC", "0")))
