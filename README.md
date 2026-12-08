# job-hunt

A personal job-search toolkit, built local-first: plain Python filters, scores and checks, and a
language model is used only where wording is needed. Everything is tested offline with fake
providers (no network, no keys). The repository is public, so it holds code, synthetic fixtures
and templates only; real resume data lives in ignored local files.

Labels used below. **Shipped**: the code and its tests are in this repository. **Exists locally**:
a working file the owner uses that is not committed here. **Planned**: designed, not built.

## What is shipped

- **Shared LLM toolkit** (`job_hunt_llm/`). Model tiers with escalation and fallback, JSON
  contracts with validators and bounded retries, input guards, a content-hash cache, a
  content-free cost ledger and a price table. Smoke-tested live once on synthetic text; the
  escalation and fallback models have never been called live.
- **Job-record extraction** (`tailoring/job_record.py`). Turns a posting into a validated record
  on the cheap tier. Every extracted skill must literally appear in the posting, and the text is
  cleaned (markup, look-alike characters, prompt-delimiter spellings) before it reaches a prompt.
  Its accuracy thresholds are pinned (`tailoring/job_record_eval.py`) but the live evaluation has
  not been run.
- **Fact inventory** (`tailoring/facts.py`, `scripts/build_fact_inventory.py`). Parses the owner's
  master resume and project inventory into atomic facts with stable content-hash ids. Nothing else
  counts as evidence.
- **Fit scoring** (`tailoring/skills.py`, `tailoring/resume_fit.py`). Deterministic and
  boundary-aware ("Java" is not "JavaScript"; "react to incidents" is not React). Hard
  constraints (work authorization per country, work mode, seniority, blocklists) are flags beside
  the score, and there is no score when the data is insufficient. The score weights are starting
  values, not calibrated on real postings.
- **Resume tailoring** (`tailoring/tailor*.py`, `resume-tailoring/tailor_resume.py`). A dry run by
  default, and a job that fails the local gate gets no tailoring call. The model picks and words
  bullets that cite fact ids, the checker verifies them, and plain code builds the resume. Two
  pairs of real runs by the owner ($0.09 in total, standard tier only) showed that the prompt cache
  works (the first call writes a prefix of about 7,000 tokens, the next reads it) and that, once the
  prompt asked for it, the model places bullets under every relevant job. Four runs on one resume
  are a smoke check, not a measurement.
- **Fact checker** (`tailoring/fact_checker.py`). See the limits below.
- **Tier evaluation** (`tailoring/tailor_eval.py`, `scripts/eval_tailoring.py`). A 12-job synthetic
  golden set plus one injection fixture, with thresholds pinned in code and in a test before any
  live run. `--live` requires `--max-spend`, a hard cap enforced before every job. The live sweep
  ran twice. The first ($0.67 of a $3.00 cap, 36 calls): every first answer passed the fact
  checker, and only Opus met every pinned threshold, because Sonnet's summary was one word under
  the 35-word minimum on one job per configuration. After the prompt stated the word range, the
  second ($0.25 of a $1.00 cap, 24 calls, Sonnet only) had both efforts meet every threshold, at
  about $0.010 a resume. Both reports are in `reports/`.
- **Job finder** (`workflows/job_finder_scrorer_v2/`). An n8n workflow that searches Adzuna every
  five hours, filters and scores with plain JavaScript (no model, no cost) and appends the promising
  postings to a Google Sheet. Its prefilter matches whole words (`java` is not `javascript`, `intern`
  is not `internal`), and the owner's blocked companies and sheet id come from environment variables
  instead of the file. 56 synthetic cases pin its behaviour (`tests/test_finder_prefilter.py`; they
  need Node or the local n8n image, and are skipped with a message if neither exists).
- **Privacy scan and pre-commit hook** (`scripts/check_public_data.py`, `.githooks/`). Emails,
  phone numbers, credential shapes and the owner's personal terms.

## Exists locally, not committed here

- **LeetCode practice loop and interview logging** (n8n webhooks, emailer, solution reviewer).
  The reviewer's model call still returns free-form HTML, with no schema, validator or retry. Three
  of these files are not committed because the public-data scan still flags them (an email address
  or a personal term); they need scrubbing first.

## Planned, not built

- LeetCode loop hardening: a JSON review contract rendered to HTML locally, a webhook shared
  secret and rate limit, delimited inputs with an injection test set, and progress analytics.
- Local retrieval over review history and interview stories (Chroma with local embeddings and a
  calibrated abstention threshold), and spaced-repetition problem selection.
- An interview-prep command that answers only from retrieved facts, with citations.
- Larger labelled evaluation sets for every task.

## What the fact checker does and does not guarantee

It does:

- Require each bullet to cite fact ids from exactly one job (or one project), and require every
  number in the bullet to appear in the cited facts (`10K` equals `10,000`; `4.5M` is not `4.5B`).
- Reject technologies, organisations, years, links and markup that the facts do not support.
- Leave headings to plain code. The model never writes an employer, role, project name, date or
  education line: the renderer copies them from the entries the bullets cite, so those are correct
  by construction rather than by checking.

It does not, and this is not a "zero hallucination" claim:

- It only compares claims with the facts file, which is only as good as the resume and project
  notes it was built from.
- Verbatim text is the easy case. On the synthetic golden set the checker rejected none of the 60
  first answers a real model gave, so it has not been seen rejecting a truthful paraphrase; that
  is one small measurement, not a guarantee on real resumes. Fabrication is covered by unit tests
  with injected fabrications, not by those sweeps.
- A bare year-like number ("2000 users") is read as a year, and a number right after a technology
  name ("Redis 10") is read as a version.
- A technology the checker has never heard of is caught only if the posting names it, it is in the
  built-in list, or it looks like one (CamelCase, letters with digits).
- Technologies are checked against the whole inventory, so one from another job passes. The
  summary and skills line are checked against all facts, not one entry.
- The organisation check is a heuristic.
- It cannot judge relevance or tone, or whether a true bullet is a good choice. Read every output
  before it goes anywhere.

## Public showcase boundary

This repository contains code, synthetic examples, and reusable templates only.
Keep resume source files, project notes, target job descriptions, generated outputs,
logs, and credentials as ignored local files. Copy the files in
`resume-tailoring/examples/` to the corresponding ignored local filenames before
running the resume tailor.

Before staging public changes, run:

```bash
python3 -m unittest discover -s tests -v
python3 scripts/check_public_data.py --repo-root .
```

## Shared LLM toolkit

`job_hunt_llm/` is the shared, local-first foundation for later resume,
job-finder, LeetCode, and interview-prep integrations. It validates structured
JSON output, retries validation failures a bounded number of times, guards
untrusted text before prompting, caches successful results by content hash, and
writes content-free usage records under ignored `logs/`.

Configure credentials and model tiers only in the git-ignored repo-root `.env`
(copy `.env.example`; `resume-tailoring/.env` is read as a fallback and real
environment variables win over both). Model routing:

- cheap: Groq `openai/gpt-oss-20b`, escalating once to `openai/gpt-oss-120b`
  when output keeps failing validation.
- standard: Anthropic `claude-sonnet-5-5`, with `claude-haiku-5-5` as a fallback
  used only when the provider returns a retryable error.
- strong: Anthropic `claude-opus-5-5`, escalating once to `claude-fable-5-2`.

Claude 5.x models reject `temperature`, so reasoning depth is set with `effort`.
Costs are estimated from `job_hunt_llm/model_prices.json` (sources and
verification date inside) and written to the ledger. Check a setup without
spending anything, then with one tiny real call per tier:

```bash
python3 scripts/smoke_llm.py --tier all
python3 scripts/smoke_llm.py --tier all --live --fresh
```

Install provider SDKs only when a local workflow needs them:

```bash
python3 -m pip install -e '.[llm]'
```

To run the same scan automatically before each commit:

```bash
git config core.hooksPath .githooks
```

Besides emails, phone numbers and credential shapes, the scan checks the owner's personal terms
(a name, past employers) read from a git-ignored `public-scrub-terms.local.txt`, one per line. A
plain line matches anywhere; write a short term as `word:<term>` to match it only as a whole word.
Findings name a term by its number, never by its text. Details: `resume-tailoring/QUICK_REFERENCE.md`.

## Try it (none of this spends money)

```bash
python3 -m unittest discover -s tests            # the whole suite, offline
python3 scripts/build_fact_inventory.py          # facts from your two source files
(cd resume-tailoring && python3 tailor_resume.py)   # dry run: sizes, hash, local fit, cost estimate
python3 scripts/eval_tailoring.py                # offline checks and cost estimate for the tier comparison
python3 -m unittest discover -s tests -p "test_finder_prefilter.py" -v   # the job finder's JavaScript (needs Node or the n8n image)
```

Anything with `--live` calls a paid model and needs an explicit decision; the tier evaluation also
needs `--max-spend`. See `resume-tailoring/QUICK_REFERENCE.md`.

---

# Job finder setup guide

The finder is an n8n workflow that runs every five hours: it searches Adzuna, filters and scores the
postings in plain JavaScript (no model, no cost) and appends the promising ones to a Google Sheet.
[DETAILS.md](DETAILS.md) explains every node, the filter and the score; [QUICK_REFERENCE.md](QUICK_REFERENCE.md)
has the commands and the fixes. Budget about 45 minutes for a first setup.

## 1. What you need

- Docker, and a free Adzuna developer account: https://developer.adzuna.com/signup
- A Google account, for the Google Sheet and an n8n Google Sheets credential.

## 2. Settings

In `n8n-data/` (local only, git-ignored) create `.env`, with no spaces around `=` and no quotes:

```bash
Adzuna_App_ID=YOUR_APP_ID
Adzuna_App_Key=YOUR_APP_KEY
JOB_FINDER_SHEET_ID=THE_ID_FROM_YOUR_SHEET_URL
JOB_FINDER_BLOCKED_COMPANIES=Example Staffing, Another Agency
```

The last line is optional: company names to skip, kept out of the workflow file on purpose. Next to
`.env`, create the `docker-compose.yml` shown in `DETAILS.md` (section 4.1). It must set
`N8N_BLOCK_ENV_ACCESS_IN_NODE=false`, because n8n blocks `$env` in expressions and Code nodes by default
and the workflow reads all four settings that way.

## 3. The sheet

Create a Google Sheet with a tab named `job_finder`, and put the 34 column names listed in `DETAILS.md`
(section 1) in its first row, exactly as written.

## 4. Start n8n and import the workflow

```bash
cd n8n-data
docker compose up -d
```

Open http://localhost:5678 and create an account. Then Workflows, the menu, Import from file, and choose
`workflows/job_finder_scrorer_v2/job_finder_scrorer_v2.json`. Open **Append to job_finder Sheet** and
select (or create) a Google Sheets OAuth2 credential: the file contains none.

## 5. Test run, then schedule

1. Run **Manual Trigger**. **Generate Searches** should show 10 items; walk the nodes to see what
   **Normalize + Filter** and **Dedupe Jobs** kept.
2. Check the `job_finder` tab for new rows. Only postings scored `apply` or `maybe` are appended.
3. Publish the workflow to run it every 5 hours while Docker is running (the export is saved inactive).

## 6. Check the filter (no money, no network)

```bash
python3 -m unittest discover -s tests -p "test_finder_prefilter.py" -v
```

This runs the workflow's own JavaScript over 56 synthetic postings, using `node` from your PATH or the
Node inside the local n8n image. If neither is available the harness tests are skipped and say so.

For setup details, the score, known limits and troubleshooting, see [DETAILS.md](DETAILS.md) and
[QUICK_REFERENCE.md](QUICK_REFERENCE.md).
