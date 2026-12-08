# Job finder: how it works, how to run it, how to change it

The finder is an n8n workflow, `workflows/job_finder_scrorer_v2/job_finder_scrorer_v2.json`. Every
five hours it searches Adzuna, filters and scores the postings in plain JavaScript (no model, no
cost) and appends the promising ones to a Google Sheet. A short setup is in the root `README.md`,
commands and fixes are in `QUICK_REFERENCE.md`, and the project rules and current status are in
`AGENTS.md`. Resume tailoring has its own guide in `resume-tailoring/README.md`.

> This replaces the guide for the first version, which wrote `applications.csv` from a
> `workflow.json` template. That file was never part of this repository and the CSV path is gone.

## 1. What a run does, node by node

1. **Every 5h** (schedule) and **Manual Trigger** both start **Generate Searches**.
2. **Generate Searches** emits 10 searches: 7 for Canada (4 remote searches with no city, plus
   Toronto twice and Vancouver once) and 3 for India (Hyderabad twice, Bengaluru once). Each carries
   a `what_exclude` string for Adzuna: `php .net c# cobol`, plus `qa sdet` on 8 of the 10.
3. **Adzuna Job Finder** (HTTP) asks Adzuna for page 1 of each search, 10 results, newest first, one
   request every 3 seconds. The keys are read as `$env.Adzuna_App_ID` and `$env.Adzuna_App_Key`.
4. **Merge Search Metadata** pairs each response with the search that made it (by position).
5. **Normalize + Filter** flattens the results into 22 fields, then drops postings (section 2).
6. **Dedupe Jobs** keeps the postings it has not seen in the last 14 days. It remembers them in the
   workflow's static data, keyed by `adzuna|id|<id>` (or `adzuna|key|<company|title|location>` when
   there is no id), and adds `dedupe_key` and `first_seen_ts`.
7. **Score Jobs** gives each posting a `fit_score` from 0 to 100 and a `decision` (section 3).
8. **Build Apply Search URL** adds `apply_search_url`, a web search for the company and title across
   the common applicant-tracking sites.
9. **If Shortlisted** passes postings whose decision is `apply` or `maybe`. **Map Sheets Row** turns
   each into the 34 columns below and **Append to job_finder Sheet** appends the row. Postings
   scored `skip` are not stored anywhere.
10. **Top 5 Shortlist** takes the five best `apply` or `maybe` postings of the run and **Build Digest
    HTML** formats them as `email_subject` and `email_html`. No node sends it: there is no email
    node in the workflow.

The 34 sheet columns, in order: `run_ts`, `source`, `country`, `search_query`, `where`, `job_id`,
`job_key`, `dedupe_key`, `title`, `company`, `location`, `normalized_location`, `is_remote_hint`,
`description`, `created_at_source`, `job_url`, `apply_search_url`, `category`, `contract_type`,
`contract_time`, `salary_min`, `salary_max`, `title_score`, `skill_score`, `location_score`,
`company_score`, `freshness_score`, `penalty_score`, `fit_score`, `decision`, `decision_reason`,
`status`, `first_seen_ts`, `notes`. A test pins this list (`sheet_columns` in
`tests/finder_prefilter/cases.json`), so a rename cannot slip in unnoticed.

## 2. What the filter drops

A posting must pass three checks, in this order:

1. **Relevance.** Its title is one of the preferred titles (software engineer, backend engineer,
   senior, staff, lead and principal variants), or its text shows a backend signal (`backend`,
   `java`, `spring`, `microservices`, `api`, `distributed`, and plurals).
2. **Deny lists.**
   - Role words are judged on the **title only**: intern, junior, student, coop, qa, tester, sdet,
     support, administrator, and their plurals. In a description these are ordinary words
     ("support our customers", "mentor junior engineers", "partner with QA").
   - Phrases that say what kind of posting it is are judged on the whole text: internship, entry
     level, co-op, help desk.
   - Technologies to avoid are judged on the title, description and search query: php, `.net`,
     `c#`, cobol, micro focus, wordpress, drupal, salesforce, servicenow, ios, android.
3. **Blocked companies.** A short default list (tcs, wipro, cognizant, hcl) plus your own names from
   the `JOB_FINDER_BLOCKED_COMPANIES` environment variable (comma separated). No personal name is
   kept in the workflow file. If n8n blocks environment access, only the default list applies.

### How terms match

A term matches only as a **whole word**, ignoring case, so `intern` does not match `internal`,
`java` does not match `javascript`, `ios` does not match `scenarios`, `qa` does not match `qatar`
and `api` does not match `capital`. A hyphen or slash beside the term still counts as a boundary
(`Java-based` matches `java`). A term that starts or ends with punctuation needs a boundary only on
its letter side, so `.net` matches `ASP.NET` but not `.network`. There is no stemming: plural forms
are listed on purpose (`interns`, `students`, `apis`).

This is the finder's own matcher. It is not `tailoring/text_match.contains_term`, which treats a
hyphen compound as a different term; that is right for resume skills and wrong here.

## 3. The score

`fit_score` is the sum of these, minus the penalties, kept between 0 and 100. It is a title, keyword
and location prefilter, not a resume fit (that is `resume_fit`, in `tailoring/`).

- **Title** (the first line that matches wins): staff backend software engineer 32, senior backend
  engineer 30, staff software engineer 28, senior software engineer 26, backend engineer 24,
  software engineer ii 22, software engineer 18.
- **Skills**, at most 35 in total: java 10, spring 8, backend 6, microservices 4, distributed 3,
  api 2, kafka 2, sql (also mysql, postgresql, sqlite, nosql) 2.
- **Location**: Canada with a remote hint 15, otherwise Toronto 15, Vancouver 12, Hyderabad 15,
  Bengaluru 10, Canada 10, India 8.
- **Company**: 10 for a company on the short preferred list.
- **Freshness**: posted within 24 hours 10, within 72 hours 7, within 7 days 4.
- **Penalties**: 20 each for php, `.net` or dotnet, `c#`, cobol in the title or description; 10 each
  for `qa` or `support` in the title; 15 for a blocked company.

Decision: `apply` at 80 or more, `maybe` at 65 or more, otherwise `skip`.

## 4. Setup

### 4.1 Docker and n8n

Install Docker, then in `n8n-data/` (local only, git-ignored) keep a `docker-compose.yml` like this
and a `.env` beside it:

```yaml
services:
  n8n:
    image: n8nio/n8n:latest
    restart: unless-stopped
    ports:
      - "5678:5678"
    environment:
      - N8N_BLOCK_ENV_ACCESS_IN_NODE=false
    volumes:
      - n8n_data:/home/node/.n8n
    env_file:
      - .env
volumes:
  n8n_data:
```

`N8N_BLOCK_ENV_ACCESS_IN_NODE=false` is needed. n8n's documentation says it blocks `$env` in
expressions and the Code node by default (`true`) and allows it only when the value is exactly
`false`. The finder reads its keys, its sheet and its blocked companies that way. Because any
workflow can then read every variable in the file that `env_file` points at, keep only what n8n
needs in it (the finder settings, plus a key that a workflow really uses). Do not point `env_file`
at the repository's root `.env`: it holds the Python toolkit's model keys, and n8n would hand them
to every workflow.

Start it with `cd n8n-data && docker compose up -d` and open http://localhost:5678.

### 4.2 Environment variables (`n8n-data/.env`)

```bash
Adzuna_App_ID=YOUR_APP_ID
Adzuna_App_Key=YOUR_APP_KEY
JOB_FINDER_SHEET_ID=THE_ID_FROM_YOUR_SHEET_URL
JOB_FINDER_BLOCKED_COMPANIES=Example Staffing, Another Agency
```

No spaces around `=`, no quotes. The Adzuna names are case-sensitive. The last line is optional.
After editing `.env`, recreate the container (`docker compose up -d --force-recreate`).

### 4.3 The Google Sheet

Create a sheet with a tab named `job_finder` and put the 34 column names from section 1 in its first
row, exactly as written. The workflow file has no credential in it: after importing, open
**Append to job_finder Sheet**, pick (or create) a Google Sheets OAuth2 credential, and check the
column mapping.

### 4.4 Import and first run

1. In n8n: Workflows, then the menu, then Import from file, and choose
   `workflows/job_finder_scrorer_v2/job_finder_scrorer_v2.json`.
2. Set the credential on the Sheets node (4.3).
3. Run **Manual Trigger**. Walk the nodes: Generate Searches shows 10 items, Adzuna Job Finder 10
   responses, then Normalize + Filter and Dedupe Jobs show what survived.
4. Check the `job_finder` tab for new rows.

The export is saved inactive. Publish the workflow in n8n to run it on the 5-hour schedule while
Docker is running.

## 5. Tests

The workflow's Code nodes are JavaScript, so the tests run them rather than copies of them.

```bash
python3 -m unittest discover -s tests -p "test_finder_prefilter.py" -v
```

- `tests/finder_prefilter/harness.js` loads the workflow JSON and runs the code of **Normalize +
  Filter**, **Score Jobs** and **Map Sheets Row** in a stub of n8n's sandbox: `items`, `$env`, a
  fixed clock. No network, no n8n, no Google, no Adzuna.
- `tests/finder_prefilter/cases.json` holds 56 synthetic cases and no real posting or company. Each
  has `expect_before` (what the original workflow did) and `expect` (what it must do now), so every
  behaviour change is visible in one file. 20 cases changed and 36 did not; no kept posting changed
  its `apply`, `maybe` or `skip` decision. It also pins the 22 fields **Normalize + Filter** hands
  on and the 34 sheet columns.
- `tests/test_finder_prefilter.py` runs the harness with `node` from your PATH, or else with the
  Node inside the local n8n image (the engine the workflow really runs on), with networking off. It
  never pulls an image. With neither available the harness tests are **skipped and say so**; the
  static checks on the workflow file still run (no long token or sheet id in the file, the node
  names, whole-word matching in both nodes, the environment-based settings).

To see what the workflow does now, run the harness in dump mode (Docker form shown):

```bash
docker run --rm --network none --user "$(id -u):$(id -g)" -v "$PWD":/repo:ro \
  --entrypoint node n8nio/n8n:latest /repo/tests/finder_prefilter/harness.js \
  --mode dump --workflow /repo/workflows/job_finder_scrorer_v2/job_finder_scrorer_v2.json \
  --cases /repo/tests/finder_prefilter/cases.json
```

## 6. Changing the lists safely

1. Edit the list in the node (for example `denyTitleTerms` in **Normalize + Filter**), in n8n and
   in the exported JSON. Remember there is no stemming: add plural forms yourself.
2. Add a case to `cases.json` that shows the change, and run the harness in dump mode.
3. Read the difference between `expect_before` and the new output deliberately, then record it in
   `expect`. Never edit `expect` just to make a test pass.
4. Run the tests, then the scan (`python3 scripts/check_public_data.py --repo-root .`) after
   `git add` of the explicit paths.

## 7. Known limits

- **Adzuna filters first.** `what_exclude` asks Adzuna to leave out any ad containing those words
  anywhere in its text. On the 8 backend searches it carries `qa` and `sdet`, so an ad that only
  says "partner with QA" never reaches this workflow, even though the local filter judges `qa` on
  the title. `support` was removed from that list because it dropped ads that only say "support
  our customers". Adzuna describes the parameter as space-separated keywords, so write single
  words: a phrase such as `quality assurance` may be read as two separate words and exclude every
  ad containing "quality" (phrase syntax is untested here). If you edit `backendExclude` in this
  file, make the same edit in the **Generate Searches** node in n8n, or re-import the workflow.
- **Only a snippet.** Adzuna returns a snippet of the description, and only page 1 (10 results) of
  each search, so matching works on little text.
- **The search text counts.** The query is part of the text searched for the backend signal, so any
  result of a search containing `backend` or `java` passes that check. This is unchanged and pinned
  by a test.
- **The penalties rarely fire.** **Normalize + Filter** already drops the same technologies and
  blocked companies, so a posting that reaches **Score Jobs** normally has `penalty_score` 0.
- **No stemming, and a domain still matches `.net`.** Plurals are listed by hand, and text such as
  `careers.example.net` is read as `.net`.
- **Company names match as words anywhere in the name**, so `hcl` also matches "Foo HCL Bar".
- **Skipped postings are not stored**, so the sheet cannot show what the filter dropped.
- **The digest is built, not sent.**

## 8. Troubleshooting

- An error about env vars being denied, or empty keys: `N8N_BLOCK_ENV_ACCESS_IN_NODE=false` is missing from
  the compose file, or the container was not recreated after the change.
- Adzuna `401`: check `Adzuna_App_ID` and `Adzuna_App_Key` (exact spelling, no quotes), then
  recreate the container.
- The Sheets node asks for a credential or cannot find the document: select a credential on the
  node, check `JOB_FINDER_SHEET_ID`, and check the tab is named `job_finder`.
- Values land in the wrong columns, or a column stays empty: the sheet's first row must match the 34
  names in section 1 exactly.
- Nothing new for days: Dedupe Jobs remembers a posting for 14 days; also check the workflow is
  published (the export is saved inactive).
- Empty results from a search: simplify its `search_query` in **Generate Searches**.
- A harness test is skipped: install Node, or have the n8n image available locally.

## 9. Keeping the public repository clean

- The workflow file holds no key: Adzuna and the sheet are `$env` expressions, and your blocked
  companies are in `.env`. Exporting from n8n can put a real sheet id back in the file; the tests fail
  on any long id or token, and the scan checks your personal terms. Run both before committing an
  export, and never commit credentials or `.env`.
- The pre-change copy of the workflow is in the git-ignored `workflows/job_finder_scrorer_v2/backups/`.
  It still holds a personal term, so it must stay untracked.
