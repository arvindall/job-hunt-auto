# Automated Job Search Pipeline - Complete Setup Guide

> Budget 45–60 minutes for first-time setup.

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
      - n8n_/home/node/.n8n
      - ../logs:/files
    env_file:
      - .env

volumes:
  n8n_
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
