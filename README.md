Merge Apify datasets and CSV, Excel or JSON files into one, remove the
duplicates, or ask them a question in SQL. Merge and dedupe need **no SQL**:
pick the sources and the column that makes two rows the same (an email, a URL,
a product ID), and every row comes back once. With SQL you get back **only the
answer**: a few exact rows instead of the whole file.

> **Try it free:** press **Start**: the example input returns real results in
> under 10 seconds. Apify's free plan ($5 of usage a month) covers about
> **1,000 queries** a month with this Actor, and anything that fails or is
> refused is never charged.

> **Compliance-friendly by design.** Files on websites are read only where the
> site's robots.txt allows any bot, under the actor's own name: no proxies, no
> logins, no CAPTCHA solving, no stealth. Your SQL runs in a locked database
> that cannot open any other file or reach the network. Anything that refuses
> it is reported and never charged. The *Data access policy* further down this
> page is written for legal and procurement reviews.

- **Merge and dedupe without code:** combine the runs of a scraper into one
  list, stack exports whose columns differ (a column one source lacks is left
  empty), and keep the first row for each email, URL or ID. Optional: ignore
  case and spaces in the key, and keep only the columns you name.
- **For AI agents:** an agent that loads a 50,000-row spreadsheet into its
  context spends a fortune in tokens and still gets the totals wrong. This
  hands it the totals, computed by a real database, for half a cent.
- **For workflows** (n8n, Make, Zapier): filter, total, group, join and pivot
  the output of one step before the next one, with no code step to maintain.
- **Files it reads:** CSV and TSV, JSON and JSON Lines, Parquet, and Excel
  (`.xlsx`, every sheet). Gzipped CSV and JSON too. Up to 20 files and
  datasets per run, 2 GB in all.
- **Joins across files:** ask one question of a sales export, a price list and
  another Actor's output together.

## Quick start

**Merge and dedupe:**

1. Pick Apify datasets (for example several runs of the same scraper), or paste file links.
2. Set **What to do** to *Merge and remove duplicates* and **Dedupe by** to the column that identifies a row, such as `url` or `email`.
3. Run. Every row comes back once, in the order the sources were given.

**Ask a question in SQL:**

1. Paste links to your files into **Files**, or pick Apify datasets.
2. Leave **SQL query** empty and run, to see every column's type and statistics.
3. Write your question in SQL using those columns and run again: you get only the answer rows.

## Who uses it

- **AI agents** that would otherwise load a whole spreadsheet into their context and still get the totals wrong.
- **Workflow builders** in n8n, Make and Zapier who need to filter, total or join data between steps without code.
- **Scraping pipelines** that run a scraper many times (per keyword, per city, per day) and need one clean list without repeats.
- **Apify users** summarising another actor's output: totals by store, counts by company, changes by day.
- **Analysts** joining a few CSV or Excel files without a database.

## Pricing: what you pay for

| Event | Price | When |
|---|---|---|
| `query` | **$0.005** ($5 per 1,000) | A query answered. A describe run (no SQL) counts as one. |
| `extra-data` | $0.005 | Each started 100 MB of input above the first 100 MB. |
| `extra-rows` | $0.01 | Each started 1,000 rows delivered beyond the first 1,000. |

A merge or dedupe is one `query`. What that looks like in practice:

- One question about a 50,000-row spreadsheet: **half a cent**.
- Deduplicating three scraper runs into 20,000 unique rows: **$0.195**
  (one query, plus 19 blocks of 1,000 rows past the first 1,000). Merge
  actors that charge per output row ($0.20 to $0.50 per 1,000) would charge
  $4 to $10 for the same 20,000 rows.
- An agent asking 20 questions a day: **about $3 a month**.

Apify's paid plans get these prices with a discount.

The first 100 MB of input and the first 1,000 result rows are included, so
almost every question costs exactly half a cent. **Never charged:**

- a query that fails (a typo, a column that does not exist): the error and the
  tables' columns come back so you, or your agent, can fix it and try again;
- a file that cannot be read, refused, missing or too large: nothing is run on
  the files that did load, because a total over part of the data is a wrong
  answer that looks right;
- a query stopped by the run's time limit, and a merge too large to deliver
  in the time left (it says how much time to give it);
- a merge or dedupe that names a column the data does not have: the error lists
  the columns there are;
- a run whose spending limit cannot cover the query: nothing is delivered.

## Input

To merge and dedupe:

```json
{
  "datasets": ["RUN1_DATASET_ID", "RUN2_DATASET_ID", "RUN3_DATASET_ID"],
  "operation": "dedupe",
  "dedupeBy": ["url"],
  "ignoreCase": true,
  "outputFields": ["url", "title", "price"]
}
```

- **What to do:** `query` (the default: SQL, or describe the data), `merge`
  (stack every source into one, matching columns by name) or `dedupe` (merge,
  then keep the first row of each key). Merge and dedupe deliver every row, up
  to 2 million.
- **Dedupe by:** the columns that make two rows the same. Several columns mean
  the combination (name and city). Empty means rows identical in every column.
  Rows with no value in any key column are all kept, since an empty email is
  not a duplicate of another empty email.
- **Ignore case and spaces in keys:** `ANN@x.com` and ` ann@x.com` are the
  same key. The row delivered keeps its original text.
- **Which row to keep:** the first of each key (the default) or the last, for
  example the newest run when it is listed last. Rows keep their original
  order either way.
- **Output columns:** deliver only these columns, in this order.
- **Add a `_source` column:** each row says which dataset or file it came from.

To ask a question in SQL:

```json
{
  "files": ["https://example.com/exports/orders.csv", "https://example.com/prices.xlsx"],
  "datasets": ["your-username~shop-products"],
  "query": "SELECT region, sum(units * unit_price) AS revenue FROM orders GROUP BY ALL ORDER BY revenue DESC",
  "maxRows": 1000
}
```

- **Files:** links to the files. Links to your own Apify key-value store
  records work too (`https://api.apify.com/v2/key-value-stores/.../records/...`).
- **Apify datasets:** pick them, or pass their IDs, for example the
  `defaultDatasetId` of another Actor's run.
- **SQL query:** DuckDB's SQL, which is standard SQL plus conveniences such as
  `GROUP BY ALL`, `PIVOT`, `QUALIFY` and `strftime`. Several statements are
  allowed; the last one is the answer.
- **Leave the query empty** to describe the data instead: one row per column
  with its type, min, max, average, null percentage and approximate number of
  distinct values. It is the cheap first call before writing a query.
- **Max rows** caps what a SQL query delivers (default 1,000, at most 10,000).
  Merge and dedupe always deliver every row.
- **File format** is detected from the file name, then the content type, then
  the first bytes. Set it only for a link with no extension.

### Table names

Each source becomes a table, in input order: `t1`, `t2`, ... Each also gets a
name from its file name (`Sales 2025.csv` is `sales_2025`, a dataset named
`user~shops` is `user_shops`), and the first is also `data`. Each Excel sheet
is its own table: the first sheet takes the file's name, the others add the
sheet name (`plan_q2`). The RESULT record lists every table and its columns.

## Output

The dataset holds the answer, one item per result row, with your column names
(a repeated name gets `_2`). The `RESULT` record in the key-value store says
what happened:

```json
{
  "outcome": "answered",
  "status": "Answered: 24 row(s) from 500 rows in 1 table(s), in 0.01s",
  "columns": [{"name": "region", "type": "VARCHAR"}, {"name": "revenue", "type": "DOUBLE"}],
  "rows_returned": 24,
  "truncated": false,
  "charged": {"query": 1},
  "tables": [{"table": "t1", "aliases": ["data", "orders"], "rows": 500, "columns": ["..."]}]
}
```

`outcome` is one of `answered`, `query_error`, `source_error`, `timed_out` and
`spending_limit`. When it is not `answered`, the dataset holds one item with an
`error` field (and, for a failed query, a `tables` field listing every column),
and the run's status message starts with "Not charged".

Values come back as plain JSON: dates and timestamps as ISO 8601 text,
decimals as numbers, lists and structs as JSON arrays and objects.

## Use it from Claude, Cursor or any MCP client

Add this Actor as a tool through Apify's MCP server, and your assistant can
query a CSV, Excel or JSON file with SQL and get back only the answer, on its own:

```json
{
  "mcpServers": {
    "apify": {
      "url": "https://mcp.apify.com?tools=fabricable_steel/sql-query-files"
    }
  }
}
```

It appears as the tool `fabricable_steel--sql-query-files`. Sign in with Apify when
asked (or add an `Authorization: Bearer <your Apify token>` header). To keep
Apify's general Store search and docs tools as well, use
`?tools=actors,docs,fabricable_steel/sql-query-files`.

## For AI agents

Call it from Apify's MCP server or any tool-calling agent. A good pattern:

1. Call with the file and no query. The rows describe every column.
2. Write the query from those column names and call again.
3. If the answer is `query_error`, the error says why and lists the columns;
   fix the query and retry. Failed queries are free.

## How it reads files, and what it will not do

- A file on a website is read only if that site's robots.txt lets any bot read
  it, and every redirect is checked against its own site's robots.txt. A
  robots.txt that cannot be read means the site is not read.
- A 401 or 403, or a bot challenge, is a refusal: reported as `blocked`, not
  charged, and never retried. It cannot read files behind a login; use a direct
  download link, or put the file in an Apify key-value store.
- Apify datasets and records are read through Apify's API with your run's own
  token, which is sent to Apify's API and nowhere else.
- Your SQL runs only after every file is loaded and the database is locked: it
  cannot read or write any other file, reach the network, install extensions,
  read environment variables or change those settings back. A query runs for at
  most 3 minutes.

## Data access policy

Written for legal, procurement and security reviews. It applies to every
StoreWatch Tools actor, and automated tests in each actor's code check it
on every change.

1. **What we read.** Web pages and files only where the site's robots.txt
   allows any bot (`User-agent: *`), and APIs published for programs, used as
   documented. This actor reads only the files and datasets you give it.
2. **Who we say we are.** Every request names the actor in its User-Agent. No
   proxies, rotating IPs or identities, fingerprint tricks, logins, cookies or
   CAPTCHA solving.
3. **When a site says no.** A 401 or 403, a bot challenge or a robots.txt
   disallow ends that site for the run. It appears in your results as
   `blocked` or `disallowed_by_robots`, is never charged, and is never retried
   under another identity.
4. **Terms of service.** We do not build for a site whose terms forbid
   automated access.
5. **Business data, not people.** We do not build profiles of people. This
   actor computes over the files you choose; what is in them, and the privacy
   law that applies to it, is yours.
6. **Polite pace.** Each file is one request; retries after errors are capped.
7. **Your data.** Files are processed in the run's temporary storage, deleted
   when the run ends. Results go to your own Apify storage; we keep no copy.

## Works well with

- [Jobs Search & Hiring Monitor](https://apify.com/fabricable_steel/hiring-monitor): query job rows across companies: counts by location, remote share, new this week.
- [Shopify Scraper & Change Alerts](https://apify.com/fabricable_steel/shopify-price-stock-monitor): compare price snapshots across stores and runs.
- [Website Contacts](https://apify.com/fabricable_steel/website-contacts): dedupe lead lists and keep the rows with a role email.
- [PDF & Documents to Markdown](https://apify.com/fabricable_steel/document-to-markdown): turn PDF and Excel tables into rows you can query here.

All of them follow the same rules: robots.txt respected, our own name on every request, and you pay only for results.

## FAQ

**How is this different from a dedupe-only Actor?** The same run can merge
sources whose columns differ, dedupe on a normalised key, pick the columns,
and, when that is not enough, answer any question in SQL over the same data:
counts per company, the newest row per URL, a join with a price list.

**Which row does dedupe keep?** The first by default: sources in the order you
gave them, rows in their own order. Set **Which row to keep** to *last* to keep
the latest instead, or use SQL to choose by a date column:
`QUALIFY row_number() OVER (PARTITION BY url ORDER BY scraped_at DESC) = 1`.

**Which SQL does it speak?** DuckDB's, which is standard SQL plus
conveniences such as `GROUP BY ALL`, `PIVOT` and `QUALIFY`.

**Is my data kept?** No. Files are read into the run's temporary storage,
which is deleted when the run ends; the answer goes to your own Apify storage.

**How do I get the results into Google Sheets, Slack or my CRM?** Use Apify's
integrations on the saved task (Google Sheets, Slack, email, Zapier, Make, or a
webhook to your own system), or download the dataset as CSV, Excel or JSON.

**Can I run it from code or an AI agent?** Yes: through Apify's API and client
libraries, or as a tool from Apify's MCP server, so agents in Claude, Cursor
and other MCP clients can call it directly.

**Is there a free way to try it?** Yes: Apify's free plan ($5 of usage a
month) covers about 1,000 queries a month with this Actor.
