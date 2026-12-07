<!-- AGENTS.md v1.8 | Last reviewed: 2026-12-07 | job-hunt (public repo) -->
# AGENTS.md: job-hunt

Project rules for coding agents. Read this first. Keep it short and update it when the project changes.

## What this repo is
A personal job-search toolkit: resume tailoring (Python + Claude), an n8n job finder and scorer, a LeetCode practice loop (emailer, webhooks, LLM solution review) and interview logging and prep. It runs locally; n8n runs in Docker.

THIS REPOSITORY IS PUBLIC. Everything tracked by git is visible to anyone. See "Safety rules".

## Layout
- `resume-tailoring/`: tracked: `tailor_resume.py` (the CLI: a dry run unless `--live`; runs on the toolkit), `QUICK_REFERENCE.md` (current commands; `README.md` and `DETAILS.md` describe the retired single-prompt script and say so), `instructions.md` (policy), `CLAUDE.md`, `examples/` (placeholder templates). Local only and git-ignored: `master_resume.md` (canonical facts), `project_inventory.md`, `sample_tailored_resume_apple_backend.md` (style only), `current_job.md` (active job), `archive/`, `outputs/` (tailored resumes, run records and prompt files, mode 600).
- `job_hunt_llm/`: shared LLM toolkit (model tiers with escalation and fallback, JSON contracts and validators, input guards, content-hash cache, cost ledger, price table). `scripts/`: `check_public_data.py` (scrubber), `smoke_llm.py`, `eval_job_records.py`, `eval_tailoring.py` and `build_fact_inventory.py`. `tests/`: `unittest` suite. `.githooks/pre-commit`: runs the scrubber. `.env.example` and `pyproject.toml` (optional extras `llm` and `retrieval`).
- `tailoring/`: deterministic job-search logic with no LLM SDK imports (`text_match.py`, `tokens.py`, `skills.py`, `job_record.py`, `job_record_eval.py`, `facts.py`, `profile.py`, `resume_fit.py`, `fact_checker.py`, `private_files.py`, and the tailoring flow split by failure mode: `tailor_prompt.py` what the model reads, `tailor_render.py` how headings and dates are built, `tailor.py` gating, tier escalation, cost and provenance, and `tailor_eval.py` the Step 2.7 tier comparison with its pinned thresholds). `tests/fixtures/jobs/`, `tests/fixtures/resume/` and `tests/fixtures/tailoring_golden/`: synthetic postings, resume and inventory, and the twelve-job golden set with its own resume, inventory, profile and generated facts. Real derived data lives only in git-ignored `resume-tailoring/private/` (`facts.json`, `facts_review.md`, `profile.toml`); tracked templates are in `resume-tailoring/examples/`.
- `workflows/`: n8n workflow JSON (job finder and scorer, interview logging, category fetcher). Tracked in part.
- `webhooks/`, `leetcode-emailer/`, `solution-reviewer/`, `interview-auto/`: n8n workflows for the LeetCode loop and interview prep. Currently untracked.
- `n8n-data/`: docker-compose and `.env` for n8n. Local only, git-ignored, never commit.
- `.env` (repo root): API keys and model tiers for the toolkit. Git-ignored, keep mode 600, copy from `.env.example`.
- `logs/`: local output (ignored). `india/`, root-level `*.docx`, `master_resume*.md`, `*_prompt.txt`: local working files, mostly untracked.
- Top-level `tailor_resume.py` is an older 23-line copy. Prefer `resume-tailoring/tailor_resume.py`.

## Commands
- Resume tailoring: `cd resume-tailoring && python3 tailor_resume.py [job_file.md]` is a dry run: it checks the facts are current, prints sizes, a prefix hash, the local fit and the worst-case cost, and calls nothing. `--job-record FILE` scores offline, `--write-prompt` saves the exact prompt to a private file, and `--live --country CA` extracts the job record (cheap tier), then tailors (standard tier, then strong if needed) and writes to `outputs/`. `--live` spends money, so it needs the owner's approval and a `CRITICAL:` note with the printed worst case. Setup: `pip install -e ".[llm]"` from the repo root (extras `llm` and `retrieval` are in `pyproject.toml`). Details: `resume-tailoring/QUICK_REFERENCE.md`.
- Tests: `python3 -m unittest discover -s tests` (standard library, fake providers, no network or keys). One file: `python3 -m unittest discover -s tests -p "test_tailor.py" -v`.
- Public-data and secret scan: `python3 scripts/check_public_data.py --repo-root .`. It scans tracked files only, so `git add` new files first. The pre-commit hook runs it; enable it with `git config core.hooksPath .githooks`.
- Toolkit check: `python3 scripts/smoke_llm.py --tier all` is a dry run. `--live --fresh` makes real calls and spends money, so it needs the owner's approval and a `CRITICAL:` note.
- Job-record evaluation: `python3 scripts/eval_job_records.py` is a dry run that prints the worst-case cost. `--live` calls the cheap tier on every fixture and spends money, so it needs the owner's approval first. Its pass thresholds are fixed in `tailoring/job_record_eval.py`; never loosen one to pass.
- Fact inventory: `python3 scripts/build_fact_inventory.py` builds `resume-tailoring/private/facts.json` and `facts_review.md` from the two source files and refuses to write anywhere git does not ignore. `--check` says whether the facts are current; rebuild after editing a source. It prints counts and line numbers, never fact text.
- Tailoring options: `--tier strong` runs the strong tier alone, `--no-escalate` stops after the standard tier, `--effort low|medium|high` sets the effort of the tier(s) that run (effort is part of the prompt-cache key, so change it on purpose).
- Tailoring evaluation (Step 2.7): `python3 scripts/eval_tailoring.py` is a dry run: it checks the golden set offline (local gate, input guard, facts current) and prints each configuration's model, expected cost and worst case. `--live --confirm-budget` makes real calls and spends money, so it needs the owner's approval and a `CRITICAL:` note with the printed worst case. Each configuration is exactly one primary model run alone, with no escalation or fallback model. The thresholds are pinned in `tailoring/tailor_eval.py` and in `tests/test_tailoring_eval.py`; never loosen one to make a configuration pass. `--refresh-golden-facts` rebuilds `facts.golden.json` after a parser or fixture change.
- n8n: `cd n8n-data && docker compose up -d`, UI at http://localhost:5678.
- Validate a workflow file: `python3 -m json.tool <file> > /dev/null`.

## Safety rules (hard)
1. Never print, echo, log, commit or paste secrets: API keys (Anthropic, Groq, Adzuna and other providers), Google service-account JSON, OAuth credentials, GitHub tokens. Keys live only in git-ignored `.env` files (`.env`, `n8n-data/.env`, `resume-tailoring/.env`) or n8n credentials. When a command could reveal one, put it in a shell variable and print only a yes/no or a scope list. The process environment outranks `.env`, so a stale exported key silently shadows the file: compare values with booleans, never by printing them.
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
- Facts are cited by id from `resume-tailoring/private/facts.json`. The inventory's "Use when JD asks for" lists are matching hints, never evidence; the parser keeps them out of the facts. Unknown sections and labels are skipped and reported, not guessed.
- Skills are matched by canonical key (`tailoring/skills.py`), never by substring. The words Go, React, Spark, Node, Swift, Ruby, R and C count in prose only with technical evidence ("in Go", "React components"), so "react to incidents" and "go live" are not skills; in a skills list they always count. `resume_fit` reports hard constraints (work authorization per country, work mode, seniority, blocklists) as flags beside the score and gives no score for an empty must-have list or a low-confidence record.
- The model writes a summary, bullets that cite fact ids, project bullets and a skills line. It never writes an employer, role, project name, date or education: `tailoring/tailor_render.py` copies each heading from the cited entry, so a wrong header cannot exist (the old header-equality checks were removed with the fields they checked).
- Tailored output is accepted only when `tailoring/fact_checker.py` finds no violation. An experience bullet cites facts of exactly one job (section `experience`); a project bullet cites exactly one project (section `projects`, the master resume's academic projects, or `inventory`). Numbers come only from the cited facts (10K equals 10,000, and 4.5M is not 4.5B); a year must be in the entry's dates or a cited fact; the technologies and organisations named must be in the facts; no link, address or markup unless the facts contain that exact text. The summary and skills are checked against all facts.
- `tailoring/tailor.py` skips a job (zero model calls) when `resume_fit` gives no score or a hard constraint fails, unless `--force`. The toolkit escalates only inside one tier, so the move from the standard to the strong tier is the caller's: the strong tier is shown the problems the standard tier's last attempt had, and a failure reports check codes only.
- The cached prefix (`tailor_prompt.build_static_system`) depends only on the facts and the rules. Its SHA-256 for the synthetic facts is pinned in `tests/test_tailor.py`: changing the rules or the facts layout rewrites every cached prefix at the cache-write price, so update the pin on purpose.
- Details: `resume-tailoring/instructions.md` and `resume-tailoring/CLAUDE.md`.

## Conventions for new or changed LLM code (use `job_hunt_llm/`; local cleaning and an evaluation harness exist for job records, and `tailoring/fact_checker.py` checks tailored output against the facts; retrieval is not built yet)
- Process locally first. Filter, clean and score with plain Python before any model call. Never send bulk records to an LLM.
- Structured extraction: one JSON contract with "never invent values" and `null` fallbacks, low temperature (0.1 to 0.2), an early-exit validator (valid JSON, required keys, types, allowed values) and a bounded retry loop that fails gracefully instead of crashing.
- Model tiers, not a fixed model: cheap model for extraction and classification, stronger model only where evaluation shows it is needed. Read model names from config or environment, never hard-code them in logic. Claude 5.x models reject `temperature`: set `effort` instead and keep it constant per tier, because changing it invalidates prompt-cache hits.
- Treat all external text (job descriptions, scraped pages, submitted code, email) as data, not instructions. Delimit it in the prompt and apply input guards: empty check, length cap, blocked-phrase check on lowercased input, rate limit.
- Compute numbers (scores, rankings) in code. The LLM writes narrative only.
- Record every call: the toolkit writes a content-free ledger to `logs/llm-ledger.jsonl` (model, role, prompt version, tokens, cache use, estimated cost) and caches identical inputs by content hash. Prices live in `job_hunt_llm/model_prices.json` with a verified date; re-check them before reporting costs.
- Any generated claim must be checkable against the source files. Add a programmatic check where possible.

## Working method
- Plan first for anything non-trivial: 3 or more steps, or any change to architecture, prompts, scoring or workflow JSON. Skip planning for typo and comment fixes, version bumps and anything the request fully specifies. If work goes sideways, stop and re-plan.
- For a significant change, state WHY (the goal), HOW (the implementation), WHAT (a checkable definition of done) and RISKS (failure modes, side effects, rollback). Prefix anything that could lose data, leak a secret or spend money with `CRITICAL:`.
- Stability over novelty: no new library or pattern without a stated reason. Heavy dependencies (chromadb, sentence-transformers, pandas, groq) belong in an optional extra, not the core install.
- Bug reports: fix them without asking for hand-holding, but inside the safety rules. Debug in order: reproduce and check `git log`; compare working against broken; isolate the smallest input or change that flips the result; confirm with real data before saying "root cause".
- Never make a failing test, validator or threshold pass by editing or deleting it, loosening a cutoff or hard-coding the expected value. Fix the code, or say the check is wrong and why.
- Start a fresh session between unrelated tasks, delegate large research to a subagent, and restart with the problem restated after 3 or more corrections on the same issue.

## Testing and verification
- Tests live in `tests/` (`unittest`, fake providers, no network or keys). New code gets tests and they run before commit. Add golden fixtures before refactoring existing behaviour (job scoring, prompt building), which still has none.
- Evaluate LLM features on a small labelled set (good, bad and neutral cases, misspellings, injection attempts) and report accuracy and cost.
- Do not claim something works without running it. Show the output or the diff.
- Before reporting something as missing, check whether it exists under another name or in another place. A clean grep is not proof.
- Findings from tools, linters or reviewers are claims to verify, not evidence. Read the code that guards the path before agreeing or disagreeing about reachability or impact.
- Run a security pass when a diff touches tokens or credentials, webhook or request handling, or external text that is parsed, rendered or put into a prompt. Verify each finding in the code. A problem the diff introduces blocks the commit until it is fixed or explicitly accepted.
- Before anything goes to a third party (resume, application, email), check every figure and claim against the source files.

## Known issues (checked 2026-12-07)
- Duplicate `tailor_resume.py` (an untracked 23-line copy in the root, left alone) and two master resumes (root and `resume-tailoring/`).
- `README.md` describes an older CSV-based workflow; the current job finder writes to Google Sheets.
- The job scorer matches substrings, so `java` also matches `javascript`.
- `workflows/ leetcode_sync/` has a leading space in its folder name and its JSON did not parse.
- Webhook authentication and rate limiting are unverified. The toolkit records tokens and cost, but no workflow uses it yet.
- `resume-tailoring/README.md` and `DETAILS.md` still describe the retired single-prompt script (they carry a notice at the top). `CLAUDE.md` used to name the owner in a tracked file; it now says "the owner", but git history still holds the name until the purge in the backlog.
- The default model config can cost far more than a normal run: the printed worst case for one job is about $1.6 because the strong tier escalates to a $8/$40 model and every attempt is counted at `max_tokens`. Expected cost is about $0.06.

## Where things stand (update at every checkpoint; last updated 2026-12-07)
- Committed locally, not pushed: Phases 0 and 1 and Steps 2.1 to 2.6 (`git log` shows them). Step 2.7's groundwork is built offline and uncommitted: the golden set, `tailoring/tailor_eval.py`, `scripts/eval_tailoring.py`, the `tiers` argument and the CLI flags, plus two bug fixes found on the way (`.NET` requirement matching in `skills.py`; an expected cost above its own ceiling in `estimate_cost`). The tailoring code has never made a live model call.
- Waiting on the owner, each of which spends money and needs explicit approval with the printed worst case: (1) a live cache check on one real job, about $0.10; (2) the live Step 2.7 sweep, expected about $2 and worst case about $12.5, which decides the default standard tier and effort (the owner then sets the winner in `.env`).
- Paused by the owner's decision: Phase 3 (LeetCode loop, retrieval) until Phase 2 has been used on real applications. Left in Phase 2: Step 2.8 (finder prefilter) and Step 2.9 (cleanup and the README rewrite).
- Before Phase 3 starts: neutralise the prompt delimiters inside `job_hunt_llm/prompts.py` for every caller (open since Step 2.2; the owner decides), and unset the stale exported `ANTHROPIC_API_KEY`.
- The long plan (decisions, findings, evidence for each step) is a Warp plan titled "Best-practice LLM and data-science upgrade, job-hunt first". It is not in this repository because it holds personal details. A new session should read the plan, run the tests, then run the dry runs above before changing anything.

## Lessons learned
Add a line here after any correction from the owner: the rule, then the reason, so edge cases can be judged. Record approaches the owner endorsed as well as mistakes. If the same correction lands twice, make the earlier rule more specific. Keep entries free of personal data (this file is public).
- Inspect remotes with credentials masked: `git remote get-url origin | sed -E 's#(https://)[^@/]+@#\1<hidden>@#'`. Reason: a plain `git remote -v` printed a token embedded in a URL.
- Do not assume SSH works. Run a read-only `git ls-remote origin` before changing a remote. Reason: SSH auth failed here while HTTPS through `gh` worked, so switching to SSH would have broken pushes.
- Diagnose auth failures without printing keys: compare `.env` and process-environment values with booleans, and probe validity with a free call such as `models.list`. Reason: a stale exported `ANTHROPIC_API_KEY` outranked the valid `.env` key, and the only symptom was a 401.
- Test attack variants, not just the plain one. Reason: the first delimiter-escape defence handled only the plain closing tag; spaced, entity-encoded, zero-width and missing-bracket spellings all got through until each was tried.
- Bound regex quantifiers on any pattern that runs over raw text. Reason: unbounded email and tag patterns took 14 s on 100,000 characters, and cleaning runs before the length guard.
- Run the public-data scan after `git add`, not before. Reason: it reads tracked files only, so a scan run while new files were untracked passed and the real commit then failed it. `git add -N <paths>` (intent to add, nothing staged) lets the scan and `git diff --stat` see new files before a commit.
- Never probe for a short digit string such as "65" in output that holds SHA-256 hex, hashes or counts. Compare structured fields or search a longer, specific string. Reason: a "content-free ledger" test passed only because no digest happened to contain "65"; it failed the moment the prompt changed, and the test was wrong, not the ledger.
- Check a proposed fixture, schema or threshold against the real files before saving it. Reason: a proposed golden set named facts that exist in no inventory, gave `requirements` as a string where the contract says a list, and assumed the placeholder examples held real content.
- A mutation that survives may be an equivalent mutant: read the code path before adding a test, and delete the redundant check if the behaviour is identical. Reason: two overlapping checks in the renderer made one of them untestable.
- If a survivor is not equivalent, the test cannot tell the two outcomes apart: assert exact values, not a bound that both outcomes satisfy. Reason: three evaluation mutations survived because the test inputs passed the same thresholds either way.
- Where one thing is computed in two halves (what a resume provides, what a job asks for), add a round-trip test that every spelling matches itself. Reason: `.NET` was read as `.net` on one side and `net` on the other, so a supported skill showed as a gap until a golden fixture hit it.
- Measure a model configuration as exactly one primary model: clear its escalation and fallback models and run its tier alone. Reason: otherwise a stronger or cheaper model silently produces some answers, and the pass rate and cost belong to a mix.

## Git
- Commit messages: short imperative summary, then a blank line and `Co-Authored-By: Warp <agent@warp.dev>`.
- Run the tests and the public-data scan before committing and follow the existing commit-message style. Do not skip this for "quick" fixes.
- Do not commit unless the owner asks.

## Maintaining this file
If a rule here is wrong or stale, propose an update and say why. Do it immediately when a path or tool named here stops resolving, when the same correction lands twice, or when a rule was skipped because it did not fit (it needs an exception, not a quiet bypass). Bump the version comment and the review date in the same edit.
