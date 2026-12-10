# CLAUDE.md — sql-query-files

An Apify actor that runs a buyer's SQL (DuckDB) over the files and Apify
datasets they give it and sells one `query` event per answer, so AI agents get
a few exact rows instead of loading a whole file into their context. Built from
the same template as `jcsellers/website-contacts` and its siblings; a fix to
shared scaffolding (CI, alert action, store test, smoke pattern) usually
belongs in all of them. Low-touch is the point: everything that can break
should tell us, and nothing should need a human to keep running.

## The rule that is not negotiable

**Read what a site lets any bot read, as ourselves, and stop when it says
no.** This is the StoreWatch Tools access rule, changed by the owner on
2026-11-26 from "only what a site serves to any visitor, plain requests only".

- **Web pages:** robots.txt is asked first, and only the rules for
  `User-agent: *` (or our own name) count. A site that allows Googlebot but
  not everyone is closed to us.
- **APIs and feeds published for programs** (Apple's lookup API, job-board
  embed APIs, RDAP, DNS-over-HTTPS) are used as documented, within their
  published limits.
- **Official APIs that need a key** are allowed only with a key the buyer
  brings, under the buyer's own agreement with that platform. We never lend
  our own account or key.
- **As ourselves:** an honest User-Agent that names us. No proxies, no
  rotating identities, no cookies or logins, no CAPTCHA solving, no stealth
  or fingerprint evasion.
- **No means no:** a 401/403, a bot challenge (Cloudflare, DataDome and the
  like) or a robots.txt disallow ends that site for the run. It is reported
  (`blocked`, `disallowed_by_robots`) and unbilled, and never retried with a
  different identity.
- **A headless browser is allowed** to render pages robots.txt allows, as a
  plain browser that says what it is. Never to get past a refusal.
- **Read the terms before building around one site.** If a site's terms
  forbid automated access, we do not build for it, whatever robots.txt says.
- **Business data, not people.** No profiles of people and no personal
  contact details collected in bulk. Contacts a company publishes for itself
  (info@, a sales line, its social accounts) are business data.

The 2025 Google and Reddit suits against scraping vendors were brought over
circumventing blocks and hiding identities, and the owner is a federal
employee. A feature that needs any of the banned things is a feature we do
not build, and a refusal shown as `blocked` is the correct outcome, not a bug
to engineer around.

**This actor** reads only the files and datasets the buyer names. A file on a
website is read only where that site's robots.txt allows, and every redirect
hop is checked against its own site's robots.txt (`sources.fetch_one`; the
client never follows redirects itself). Apify datasets and key-value store
records go through Apify's API with the run's token, sent to that API's host
only; a signed redirect from the API is followed without it.

**The buyer's SQL is untrusted code.** `engine.py` loads every source first,
then `Engine.lock()` sets `enable_external_access = false` and
`lock_configuration = true`: no file or network access, no extensions, no
settings changes, no `getenv`. The query runs only after that, with a time
limit. `tests/test_engine.py` tries each escape against a locked engine and
`tests/test_policy.py` pins the order. Never load anything, or give DuckDB a
reader of its own (httpfs, a path from the buyer), after the lock.

`tests/test_policy.py` pins how this actor keeps the rule: only `http.py`
sends requests, robots.txt is asked before every download and hop, cookies are
refused, the lock comes before the query. Change a pin only together with the
feature that needs it, never to make a test pass.

## Billing rules (README promises them to buyers; change both together)

- `query`: one per query answered. A describe run (no SQL) is one query.
- `extra-data`: one per started 100 MB of input above the first 100 MB.
- `extra-rows`: one per started 1,000 rows delivered beyond the first 1,000.
  A merge or dedupe (`operations.py`, no SQL) is one `query`; it delivers
  every row, refuses a result it cannot deliver in the time left, and the
  spending check covers all its charges together (`Sink.can_afford`).
- Never billed: a failed query, a source that cannot be read (nothing runs on
  partial data: a total over part of the data is a wrong answer that looks
  right), a query stopped by the time limit, a run whose spending limit cannot
  cover the charges (nothing is delivered). All pinned in `tests/test_run.py`.
- A failure delivers one dataset item with an `error` field (a failed query
  also lists every table's columns, so an agent can fix and retry) and a status
  message starting "Not charged".

## Shared code

The run deadline and the other modules every actor shares (memory store,
collapse guard, batched delivery, the access-rule client pieces, per-site
pacing) live in `jcsellers/storewatch-core`, pinned in `pyproject.toml` to a
release commit's archive. Fix them there, with a test, and move actors to the
new commit with its `scripts/bump.py`; never copy one back in. Shared setup
files (CI, dependency audit, Dependabot, pre-commit) come from its `template/`;
its `scripts/sync_template.py` reports drift. Files this repo keeps as its own
are listed in `.template-keep`.

## Before you push

Run `make verify`. CI runs exactly that: pre-commit hooks, strict pyright on
`src/`, a 90% coverage floor, and `make smoke`, which runs the real Apify entry
point on local storage.

## Layout

- `http.py`: the only code that sends requests; the access policy and robots.txt.
- `sources.py`: each source to disk (robots.txt on every hop) and into a table;
  table names (`t1`, `data`, the file name).
- `formats.py`: which format a file is; Excel sheets to CSV.
- `engine.py`: DuckDB, the lock, the time limit, values as plain JSON.
- `operations.py`: merge and dedupe, built from checked and quoted column names.
- `run.py`: input, orchestration and billing, platform-free and fully tested.
- `main.py`: thin Apify SDK wiring.
- `samples/`: the input prefill and the Store examples read these files from the
  account's public key-value store `storewatch-samples` (readable by name), so
  example links never name the owner. `ops-publish-samples.yml` copies them
  there on every change to `samples/`.

## Things a human reads: render them

The status message, the RESULT record and the README are what buyers and
their AI agents read. After changing any of them, run `make smoke` and read the
output, not just the assertions.
