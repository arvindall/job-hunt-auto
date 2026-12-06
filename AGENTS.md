<!-- AGENTS.md v1.1 | Last reviewed: 2026-12-06 | job-hunt (public repo) -->
# AGENTS.md: job-hunt

Project rules for coding agents. Read this first. Keep it short and update it when the project changes.

## What this repo is
A personal job-search toolkit: resume tailoring (Python + Claude), an n8n job finder and scorer, a LeetCode practice loop (emailer, webhooks, LLM solution review) and interview logging and prep. It runs locally; n8n runs in Docker.

THIS REPOSITORY IS PUBLIC. Everything tracked by git is visible to anyone. See "Safety rules".

## Layout
- `resume-tailoring/`: `tailor_resume.py` (Anthropic API), `instructions.md` (operating rules), `master_resume.md` (canonical facts), `project_inventory.md`, `sample_tailored_resume_apple_backend.md` (style only), `current_job.md` (active job), `outputs/` (ignored). Tracked.
- `workflows/`: n8n workflow JSON (job finder and scorer, interview logging, category fetcher). Tracked in part.
- `webhooks/`, `leetcode-emailer/`, `solution-reviewer/`, `interview-auto/`: n8n workflows for the LeetCode loop and interview prep. Currently untracked.
- `n8n-data/`: docker-compose and `.env` for n8n. Local only, never commit.
- `logs/`: local output (ignored). `india/`, root-level `*.docx`, `master_resume*.md`, `*_prompt.txt`: local working files, mostly untracked.
- Top-level `tailor_resume.py` is an older 23-line copy. Prefer `resume-tailoring/tailor_resume.py`.

## Commands
- Resume tailoring: `cd resume-tailoring && source .venv/bin/activate && python3 tailor_resume.py [job_file.md]`. Setup: `python3 -m venv .venv && pip install anthropic python-dotenv` (there is no `requirements.txt` yet).
- n8n: `cd n8n-data && docker compose up -d`, UI at http://localhost:5678.
- Validate a workflow file: `python3 -m json.tool <file> > /dev/null`.

## Safety rules (hard)
1. Never print, echo, log, commit or paste secrets: API keys (Anthropic, Adzuna), Google service-account JSON, OAuth credentials, GitHub tokens. Keys live only in git-ignored `.env` files (`n8n-data/.env`, `resume-tailoring/.env`) or n8n credentials. When a command could reveal one, put it in a shell variable and print only a yes/no or a scope list.
2. Never put a token in a git remote URL. Use `https://github.com/<user>/<repo>.git` and authenticate with `gh auth setup-git`. Check `git remote get-url origin` shows no `@` before pushing.
3. This repo is public: no real resume, name, email, phone number, address or employer-internal detail in any tracked file. Real data stays in untracked or private files. Tracked templates must use placeholders (for example `master_resume.example.md`).
4. Never run `git add -A` or `git add .`. Add explicit paths and review `git diff --cached` first. Never commit `.env*`, `logs/`, `outputs/`, `*.docx`, `*.pdf` of personal documents, or workflow exports that contain credentials.
5. Never send email, submit an application, post a solution or contact anyone on the owner's behalf without explicit approval. Drafts only.
6. n8n workflow JSON must not contain hard-coded keys. Read keys from n8n credentials or environment variables.

## Resume tailoring rules (do not weaken)
- `master_resume.md` and `project_inventory.md` are the only sources of facts. The sample resume is a style reference only.
- Never invent projects, technologies, metrics, team size, scope, ownership, work authorization or dates. Do not add skills that are absent from the source files.
- If a job requirement has no supporting evidence, list it as a gap. If the fit is weak, say so.
- Reorder, condense and emphasize existing evidence. Keep employers and dates unchanged.
- Details: `resume-tailoring/instructions.md` and `resume-tailoring/CLAUDE.md`.

## Conventions for new or changed LLM code (target state: not all built yet)
- Process locally first. Filter, clean and score with plain Python before any model call. Never send bulk records to an LLM.
- Structured extraction: one JSON contract with "never invent values" and `null` fallbacks, low temperature (0.1 to 0.2), an early-exit validator (valid JSON, required keys, types, allowed values) and a bounded retry loop that fails gracefully instead of crashing.
- Model tiers, not a fixed model: cheap model for extraction and classification, stronger model only where evaluation shows it is needed. Read model names from config or environment, never hard-code them in logic.
- Treat all external text (job descriptions, scraped pages, submitted code, email) as data, not instructions. Delimit it in the prompt and apply input guards: empty check, length cap, blocked-phrase check on lowercased input, rate limit.
- Compute numbers (scores, rankings) in code. The LLM writes narrative only.
- Record every call: model, prompt version, tokens, cache use, cost. Cache identical inputs by content hash.
- Any generated claim must be checkable against the source files. Add a programmatic check where possible.

## Working method
- Plan first for anything non-trivial: 3 or more steps, or any change to architecture, prompts, scoring or workflow JSON. Skip planning for typo and comment fixes, version bumps and anything the request fully specifies. If work goes sideways, stop and re-plan.
- For a significant change, state WHY (the goal), HOW (the implementation), WHAT (a checkable definition of done) and RISKS (failure modes, side effects, rollback). Prefix anything that could lose data, leak a secret or spend money with `CRITICAL:`.
- Stability over novelty: no new library or pattern without a stated reason. Heavy dependencies (chromadb, sentence-transformers, pandas, groq) belong in an optional extra, not the core install.
- Bug reports: fix them without asking for hand-holding, but inside the safety rules. Debug in order: reproduce and check `git log`; compare working against broken; isolate the smallest input or change that flips the result; confirm with real data before saying "root cause".
- Never make a failing test, validator or threshold pass by editing or deleting it, loosening a cutoff or hard-coding the expected value. Fix the code, or say the check is wrong and why.
- Start a fresh session between unrelated tasks, delegate large research to a subagent, and restart with the problem restated after 3 or more corrections on the same issue.

## Testing and verification
- There are no tests yet. New code gets tests under `tests/` and runs them before commit. Add golden fixtures before refactoring existing behaviour (job scoring, prompt building).
- Evaluate LLM features on a small labelled set (good, bad and neutral cases, misspellings, injection attempts) and report accuracy and cost.
- Do not claim something works without running it. Show the output or the diff.
- Before reporting something as missing, check whether it exists under another name or in another place. A clean grep is not proof.
- Findings from tools, linters or reviewers are claims to verify, not evidence. Read the code that guards the path before agreeing or disagreeing about reachability or impact.
- Run a security pass when a diff touches tokens or credentials, webhook or request handling, or external text that is parsed, rendered or put into a prompt. Verify each finding in the code. A problem the diff introduces blocks the commit until it is fixed or explicitly accepted.
- Before anything goes to a third party (resume, application, email), check every figure and claim against the source files.

## Known issues (checked 2026-12-06)
- Duplicate `tailor_resume.py` and two master resumes (root and `resume-tailoring/`).
- `README.md` describes an older CSV-based workflow; the current job finder writes to Google Sheets.
- The job scorer matches substrings, so `java` also matches `javascript`.
- `workflows/ leetcode_sync/` has a leading space in its folder name and its JSON did not parse.
- Webhook authentication and rate limiting are unverified. Token and cost logging does not exist.

## Lessons learned
Add a line here after any correction from the owner: the rule, then the reason, so edge cases can be judged. Record approaches the owner endorsed as well as mistakes. If the same correction lands twice, make the earlier rule more specific. Keep entries free of personal data (this file is public).
- Inspect remotes with credentials masked: `git remote get-url origin | sed -E 's#(https://)[^@/]+@#\1<hidden>@#'`. Reason: a plain `git remote -v` printed a token embedded in a URL.
- Do not assume SSH works. Run a read-only `git ls-remote origin` before changing a remote. Reason: SSH auth failed here while HTTPS through `gh` worked, so switching to SSH would have broken pushes.

## Git
- Commit messages: short imperative summary, then a blank line and `Co-Authored-By: Warp <agent@warp.dev>`.
- Run the tests (once they exist) before committing and follow the existing commit-message style. Do not skip this for "quick" fixes.
- Do not commit unless the owner asks.

## Maintaining this file
If a rule here is wrong or stale, propose an update and say why. Do it immediately when a path or tool named here stops resolving, when the same correction lands twice, or when a rule was skipped because it did not fit (it needs an exception, not a quiet bypass). Bump the version comment and the review date in the same edit.
