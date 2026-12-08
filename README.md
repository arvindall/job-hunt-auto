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
  bullets that cite fact ids, the checker verifies them, and plain code builds the resume.
  **It has never made a live model call**, so the prompt-cache saving is designed and unit-tested
  but unverified.
- **Fact checker** (`tailoring/fact_checker.py`). See the limits below.
- **Tier evaluation** (`tailoring/tailor_eval.py`, `scripts/eval_tailoring.py`). A 12-job synthetic
  golden set plus one injection fixture, with thresholds pinned in code and in a test before any
  live run. `--live` requires `--max-spend`, a hard cap enforced before every job. The live sweep
  has not been run.
- **Privacy scan and pre-commit hook** (`scripts/check_public_data.py`, `.githooks/`). Emails,
  phone numbers, credential shapes and the owner's personal terms.

## Exists locally, not committed here

- **Job finder** (n8n). A workflow that searches Adzuna, filters and scores with plain code (no
  model cost) and writes to Google Sheets. Known issue: its prefilter matches substrings, so
  `java` also matches `javascript`.
- **LeetCode practice loop and interview logging** (n8n webhooks, emailer, solution reviewer).
  The reviewer's model call still returns free-form HTML, with no schema, validator or retry.

## Planned, not built

- A finder prefilter with whole-word matching, covered by fixtures (Step 2.8).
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
- Verbatim text is the easy case. The false-positive rate on a model's paraphrases is unknown until
  a live run.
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
```

Anything with `--live` calls a paid model and needs an explicit decision; the tier evaluation also
needs `--max-spend`. See `resume-tailoring/QUICK_REFERENCE.md`.

---

# Job finder setup guide (older, CSV-based)

> **Older guide, kept until Step 2.8.** Everything below describes the first version of the job
> finder, which appended to `applications.csv` from a `workflow.json` template that is not part of
> this repository. The finder in use now writes to Google Sheets and its prefilter is being
> reworked, so node names, item counts and output paths below are out of date. The Docker, `.env`
> and n8n start-up steps may still help you get n8n running.
>
> Budget 45–60 minutes for first-time setup.

## 1. What You're Building

A system that runs every 5 hours, searches Adzuna for Java/C++ backend jobs in Canada and India, deduplicates, and appends them to `applications.csv`.

---

## 2. Prerequisites

- Mac, Windows, or Linux computer
- Docker installed
- Adzuna developer account: https://developer.adzuna.com/signup

---

## 3. Directory Layout

```bash
mkdir -p ~/job-hunt/n8n-data
mkdir -p ~/job-hunt/logs
cd ~/job-hunt/n8n-data
```

---

## 4. Environment (.env)

Create `~/job-hunt/n8n-data/.env`:

```bash
Adzuna_App_ID=YOUR_APP_ID
Adzuna_App_Key=YOUR_APP_KEY
```

No spaces around `=`.

---

## 5. docker-compose.yml

In `~/job-hunt/n8n-data/docker-compose.yml`:

```yaml
version: '3.8'

services:
  n8n:
    image: n8nio/n8n:latest
    container_name: n8n-job-hunt
    restart: unless-stopped
    ports:
      - "5678:5678"
    environment:
      - N8N_RESTRICT_FILE_ACCESS_TO=/files
      - N8N_BLOCK_FILE_ACCESS_TO_N8N_FILES=false
      - N8N_ENFORCE_SETTINGS_FILE_PERMISSIONS=false
      - NODE_FUNCTION_ALLOW_BUILTIN=fs
    volumes:
      - n8n_data:/home/node/.n8n
      - ../logs:/files
    env_file:
      - .env

volumes:
  n8n_data:
    driver: local
```

---

## 6. Fix Permissions (Mac/Linux)

```bash
cd ~/job-hunt
sudo chown -R 1000:1000 logs
sudo chmod 777 logs
```

Windows: skip.

---

## 7. Start n8n

```bash
cd ~/job-hunt/n8n-data
docker compose up -d
```

Open http://localhost:5678, create an account.

If n8n doesn’t start, see QUICK_REFERENCE.md.

---

## 8. Import Workflow JSON

1. Save the separate `workflow.json` file from this repo (template).
2. In n8n: Workflows → Add workflow → ⋮ → Import from file → select `workflow.json`.
3. You should see a straight line of 9 nodes from “Every 5h (5/day)” to “Write to Disk”.

---

## 9. Test Run

1. Click **Execute workflow**.
2. Wait ~30s; all nodes should turn green.
3. Check CSV:

```bash
cat ~/job-hunt/logs/applications.csv
```

You should see a header and some rows with CA/IN jobs.

---

## 10. Activate Schedule

Click **Publish** in n8n. Workflow now runs every 5 hours while Docker is running.

---

## 11. Where Things Live

- Workflow: in n8n UI
- Config: `~/job-hunt/n8n-data/docker-compose.yml`, `.env`
- Output: `~/job-hunt/logs/applications.csv`
- Quick fixes: `QUICK_REFERENCE.md`


For full details and troubleshooting, see [DETAILS.md](DETAILS.md) and [QUICK_REFERENCE.md](QUICK_REFERENCE.md).
