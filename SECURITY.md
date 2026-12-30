# Security policy

deja-browser drives a real browser profile and can hold references to secrets, so a bug here can
expose a session or a credential.

## Reporting a vulnerability

Please report it privately through GitHub: the repository's **Security** tab, then **Report a
vulnerability**. Do not open a public issue for it.

Useful in a report: the version, your OS and browser, and the smallest steps that reproduce it.
Never attach cookies, tokens, a browser profile directory or a real `config.toml`.

## What counts

- A way to make the tool open a connection other than to `127.0.0.1` or a feature you enabled
  (see `tests/egress/run.sh`).
- A secret value printed, logged, returned to the agent or written into a recipe.
- The CDP port or profile reachable from outside the local machine.
- Bypassing the refused-host list in a way the README says it prevents. (The README already notes
  it is a guard rail, not a lock.)

- Anything the agent can get through `deja-cdp` or `deja-browser` of a tab `bw-fill --id-field` typed a document or card number into.

## Tabs `bw-fill` typed a document or card number into

Contact details (name, birthday, phone, e-mail, postcode, address, company, job title) are typed into the page and nothing
more: the agent sees that page like any other, so they reach your model provider, and a recording of the visit can hold them.

Document and card numbers are typed only with `--id-field`. Such a tab is shut as a whole, not searched for values: from
before the first key until it is closed, every action on it is refused except `handoff` (message and timeout only) and
`close_session`; `bw-fill` itself reports the names of the fields and a fixed state for each. The mark is a file in the
browser profile, so a daemon restart, `DEJA_BROWSER_DAEMON=0` or another config on the same profile does not
lift it. Tabs it opens, tabs that opened it and tabs that can't be told from those are shut too, and while it
is open so are other tabs on the same site. An action that does not say how it deals with such a tab does not run.

After the first such fill the browser's own pages (history, `chrome://`, the CDP port's lists) stay refused in that profile for
good. A dialog on a shut tab is left to the user for up to two minutes; until it is answered, other programs may be unable
to connect to the browser.

It does not protect against:

- a number the user types into the page themselves: that tab is not shut, and the agent can read it;
- the site: it gets what is typed, some sites before anything is submitted, and may show it again to a later
  visit (a profile page, a "welcome back"). Once the tab is closed, the site opens as usual;
- scripts in the page, also one the agent put there before the fill, that send it to another server;
- anything outside this package: a program that talks to the CDP port, reads the browser profile, takes a picture
  of the screen or unlocks the vault itself. An agent with a shell can do all of these;
- files the page saves to disk, and what you tell the agent yourself.

## Supported versions

Only the latest release receives fixes.
