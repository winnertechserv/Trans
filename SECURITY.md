# Security

Trans handles brokerage data, so please treat issues here as sensitive.

## Reporting

**Do not open a public issue.** Use GitHub's private advisory form:
<https://github.com/winnertechserv/trans/security/advisories/new>

Include what you did, what happened, and what you expected. A proof of concept helps but
is not required to report something.

## What Trans does with your data

Worth knowing before you audit it, and worth preserving if you contribute:

- **Everything is local.** The database is a SQLite file in the repo directory. The server
  binds to `127.0.0.1` only. The one exception is the public demo, below.
- **No secret is ever read from a config file.** The Anthropic API key comes from
  `ANTHROPIC_API_KEY` and the Paytm statement password from `PAYTM_PDF_PASSWORD`, both
  environment variables only. A secret in a JSON file gets copied, backed up, and pasted
  into chats.
- **Broker access is read-only.** Trans never calls an endpoint that places, modifies or
  cancels an order.
- **Nothing is uploaded** except a database snapshot to a Google Drive folder you
  configure, and only when you ask for one. There is no telemetry.
- **Personal data is kept out of git** by `scripts/check_clean.py`, enforced by git
  hooks. It refuses any file, commit message or branch name that mentions a ticker, folio
  or account number from your own database and config. `sync/inbox` and `sync/archive` are ignored wholesale.

## Other websites

Any site open in your browser can send requests to `127.0.0.1`. Trans (`app/guard.py`)
answers only its own page: it refuses API requests the browser marks as coming from another
site, any request addressed to a name that is not this computer's, and being shown inside
another site's page. If you reach Trans under another name, list it in `allowed_hosts` in
`config.json`.

## The public demo

`TRANS_PUBLIC_DEMO=1` (`app/public.py`) is the only way the server listens beyond loopback,
and it can serve nothing but the invented sample:

- Every request is a demo request. No header, cookie or button reaches a real database.
- It refuses to start if a `portfolio.db` or `config.json` is in the folder.
- It is read-only. Endpoints that save are refused, and SQLite refuses the write as well.
- Errors give no paths or internals, and the page may load nothing from another site.

Never put your own portfolio behind it. Trans has no login.

The copy that goes online has no server at all: it is the answers of that demo saved as files
([how it is deployed](docs/DEPLOYING.md)). They are made from a copy of the code and the sample
alone, and the build stops if an answer names a folder on the computer it ran on.

## Scope

In scope: anything that leaks portfolio data off the machine, exposes the server beyond
loopback outside the public demo, gets the public demo to save or to read a real file, lets another website read or change
anything, writes a secret to disk, or lets crafted broker data execute code.

Out of scope: the fact that `portfolio.db` is unencrypted at rest — it is your file on
your machine, and disk encryption is the operating system's job.
