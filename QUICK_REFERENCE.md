# Quick reference: the job finder (n8n + Adzuna + Google Sheets)

A cheat sheet for the workflow in `workflows/job_finder_scrorer_v2/`. How it works and how to set it
up: `DETAILS.md`. Resume tailoring has its own sheet: `resume-tailoring/QUICK_REFERENCE.md`.

---

## Start, stop, look

```bash
cd n8n-data                       # local only, git-ignored
docker compose up -d              # start in the background
docker compose down               # stop
docker compose restart            # restart (does NOT re-read .env: see below)
docker compose up -d --force-recreate   # recreate, so a changed .env or compose file applies
docker compose logs --tail=50 n8n
docker compose logs -f n8n        # follow
```

n8n is at http://localhost:5678. The export is saved inactive: publish the workflow in n8n to run
it every 5 hours while Docker is running.

---

## Settings that live outside the workflow file

All in `n8n-data/.env` (no spaces around `=`, no quotes), passed in by `env_file: .env`:

| Variable | What it is |
|----------|------------|
| `Adzuna_App_ID`, `Adzuna_App_Key` | Adzuna keys (names are case-sensitive) |
| `JOB_FINDER_SHEET_ID` | the id in your Google Sheet's URL |
| `JOB_FINDER_BLOCKED_COMPANIES` | optional, comma separated company names to skip |

The compose file also needs `N8N_BLOCK_ENV_ACCESS_IN_NODE=false`; n8n blocks `$env` without it.
After any change: `docker compose up -d --force-recreate`.

---

## Where things are

| Item | Path |
|------|------|
| The workflow | `workflows/job_finder_scrorer_v2/job_finder_scrorer_v2.json` |
| n8n config and settings | `n8n-data/docker-compose.yml`, `n8n-data/.env` (never commit) |
| Output | the `job_finder` tab of your Google Sheet (34 columns, see `DETAILS.md`) |
| Tests and cases | `tests/test_finder_prefilter.py`, `tests/finder_prefilter/` |
| Pre-change copy of the workflow | `workflows/job_finder_scrorer_v2/backups/` (git-ignored, holds a personal term) |
| n8n's own data | the Docker volume mounted at `/home/node/.n8n` (`docker volume ls`) |

---

## Error to fix

| Problem | Fix |
|---------|-----|
| Cannot connect to the Docker daemon | Start Docker Desktop (Mac, Windows) or `sudo systemctl start docker` (Linux). |
| Port 5678 already in use | `lsof -i :5678`, stop what holds it, then `docker compose up -d`. |
| Env vars denied, or the Adzuna keys are empty | `N8N_BLOCK_ENV_ACCESS_IN_NODE=false` in the compose file, then `--force-recreate`. |
| Adzuna `401` | Check `Adzuna_App_ID` and `Adzuna_App_Key` in `n8n-data/.env`, then `--force-recreate`. |
| The Sheets node wants a credential, or cannot find the document | Pick a Google Sheets OAuth2 credential on **Append to job_finder Sheet**; check `JOB_FINDER_SHEET_ID` and that the tab is named `job_finder`. |
| Values in the wrong columns | The sheet's first row must be exactly the 34 column names in `DETAILS.md`. |
| Nothing new for days | Dedupe Jobs remembers a posting for 14 days; check the workflow is published. |
| A search returns nothing | Simplify its `search_query` in **Generate Searches**. |
| Harness tests are skipped | Install Node, or have the `n8nio/n8n` image available locally (nothing is pulled). |

---

## The numbers worth remembering

- 10 searches per run (7 Canada, 3 India), 10 results each from page 1: up to 100 postings per run.
- `fit_score` 0 to 100: `apply` at 80 or more, `maybe` at 65 or more, otherwise `skip`. Only
  `apply` and `maybe` rows reach the sheet.
- Adzuna is called 10 times per run, every 5 hours. Check your Adzuna dashboard for your plan's
  daily limit before adding searches.

---

## Change a list safely

The lists are at the top of **Normalize + Filter** (`denyTitleTerms`, `denyTextPhrases`,
`denyTechTerms`, `backendSignalTerms`, `preferredTitleTerms`) and **Score Jobs**. Terms match as
whole words, ignoring case, with no stemming, so add plurals yourself.

1. Edit the list (in n8n and in the exported JSON).
2. Add a case to `tests/finder_prefilter/cases.json` and run the harness in dump mode (the command is
   in `DETAILS.md`, section 5).
3. Read the change, record it in `expect`, never to just pass.
4. `python3 -m unittest discover -s tests -p "test_finder_prefilter.py" -v`, then
   `git add <explicit paths>` and `python3 scripts/check_public_data.py --repo-root .`.

Examples:

```javascript
// Role words are judged on the title only
const denyTitleTerms = ['intern', 'interns', 'junior', 'qa', 'support', /* ... */];

// Technologies are judged on title, description and search query
const denyTechTerms = ['php', '.net', 'c#', 'cobol', /* ... */];
```

To block a company without writing its name in the file, add it to `JOB_FINDER_BLOCKED_COMPANIES`
in `n8n-data/.env` and recreate the container.

---

## Backup and restore

- The data lives in your Google Sheet; n8n keeps only the workflow and its 14-day memory of seen
  postings.
- Back up the workflow: in n8n, download the workflow as JSON. Before committing an export, run the
  tests and the scan: an export can bring a real sheet id back into the file, and the tests fail on
  any long id or token.
- Restore: `docker compose down`, then `docker compose up -d`, then import the JSON in n8n and
  re-select the Sheets credential. (Removing n8n's Docker volume deletes its data, including the
  seen-postings memory and saved credentials: only if the volume is corrupt.)

---

## When to ask for help

Include: the full error, the output of `docker compose logs --tail=50 n8n`, which node failed, and
your OS and Docker Desktop version. Never paste `.env` contents, keys or your sheet id.
