# Quick reference: resume tailoring

The old free-text script (`OUTPUT_MODE`, `ANTHROPIC_MODEL`, one big prompt) is gone. Tailoring now
runs on the shared toolkit: the model picks and words bullets from your verified facts, and
plain Python checks every claim and copies the headings and dates from your own files.

## Setup (once)

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[llm]"                      # from the repo root: anthropic, groq, python-dotenv
cp .env.example .env && chmod 600 .env       # add your keys; model tiers are LLM_*_MODEL
cp resume-tailoring/examples/profile.example.toml resume-tailoring/private/profile.toml   # then edit it
python3 scripts/build_fact_inventory.py      # master_resume.md + project_inventory.md -> private/facts.json
```

Rebuild the facts whenever you edit `master_resume.md` or `project_inventory.md`. The CLI refuses
to run on facts that no longer match them (`--check` on the build script tells you the same).

## Every day

```bash
cd resume-tailoring

# 1. Dry run (the default). No model call, no cost. Shows sizes, a hash, local fit, and prices.
python3 tailor_resume.py                                        # reads current_job.md
python3 tailor_resume.py archive/some_job.md
python3 tailor_resume.py --job-record record.json --country CA  # local fit score and gate verdict

# 2. Read exactly what the model would receive (a private, git-ignored file).
python3 tailor_resume.py --job-record record.json --country CA --write-prompt

# 3. Spend the money. --country is required: work authorization is per country.
python3 tailor_resume.py current_job.md --country CA --company "Example Co" --live --save-record
```

Outputs land in `resume-tailoring/outputs/` (git-ignored, mode 600): the Markdown resume and a
`.json` with the model's own output, the fit result, the prefix hash and what the run cost. The
terminal gets paths and counts, not the resume; add `--print` to see it.

| Flag | Meaning |
| --- | --- |
| `--live` | Call the models. Without it nothing is sent anywhere. |
| `--country CA` | Country of the job (two letters). Needed with `--live`. |
| `--company NAME` | For the blocklist and so the company name may appear in the text. |
| `--job-record FILE` | Use a saved or hand-written job record; skips the cheap-model extraction. |
| `--save-record` | Save the extracted record in `outputs/` so you can iterate without paying again. |
| `--force` | Tailor even when the local gate would skip the job. |
| `--write-prompt` | Save the exact prompt to a private file. |
| `--print` | Also print the Markdown. |
| `--tier strong` | Run the strong tier alone (default: the standard tier first, then the strong tier if the checker rejects it). |
| `--no-escalate` | Stop after the standard tier instead of falling back to the strong tier. |
| `--effort low|medium|high` | Reasoning effort for the tier(s) that run. It is part of the toolkit's local cache key, so a changed effort is re-run, not served from the cache; the provider's cached prefix is shared across efforts. |

Exit codes: 0 done, 1 error or no acceptable output, 2 bad usage, 3 skipped by the local gate.

## When something looks wrong, look at three boundaries

1. **Input:** `private/facts.json`, the file from `--write-prompt`, and `fact_sources`, `prefix` and
   `fit` in the run's `.json`. Source files that changed since the facts were built stop the run
   before any model call.
2. **Model and contract:** `model_output`, `attempts` and `earlier_check_codes` in the `.json`, and on
   a failure the check codes in the error line (`number_not_in_cited_facts`,
   `technology_not_in_facts`, `citations_span_entries`, ...). A response with extra fields (an
   employer, a role, a date range) is rejected by the toolkit's contract check before the fact
   checker runs. If the model's JSON is truthful and a code still fired, the checker rule is too
   strict; if the JSON is wrong, adjust the prompt.
3. **Placement and rendering:** `placed` in the `.json` (the entry each bullet went under, plus
   `jobs_without_bullets`) and the `.md`. Headings and dates are copied from your own entries, so a
   wrong one means a wrong source file: fix it and rebuild the facts.

A failed run writes no `.json` and keeps no model text, by design: the error line has the codes.
`DETAILS.md` section 3 explains each boundary and section 4 lists every check code.

Run one module's tests instead of all of them:

```bash
python3 -m unittest discover -s tests -p "test_tailor.py" -v
```

## Compare model tiers (Step 2.7)

Run from the repository root. The first command is free; the second spends money.

```bash
python3 scripts/eval_tailoring.py                           # dry run: offline checks, cost per configuration, a suggested cap
python3 scripts/eval_tailoring.py --configs opus-5.5-medium # only some configurations
python3 scripts/eval_tailoring.py --live --max-spend 3.00   # SPENDS MONEY: needs your explicit decision
```

- A configuration is a tier plus an effort level (`sonnet-5.5-medium`, `sonnet-5.5-high`,
  `opus-5.5-medium`). Each runs alone on 12 synthetic jobs, with no escalation or fallback model.
- `--max-spend USD` is required with `--live` and has no default, so `--live` alone cannot spend. It
  is a hard cap: before every job the script sums the ledgers and starts the job only if everything
  spent so far plus that job's worst case fits under the cap. An unknown price counts as unlimited
  spend, and a model without a price entry refuses `--live`. The dry run prints a suggested cap.
- A sweep the cap stops early is marked INCOMPLETE, selects no winner, and names the configurations
  it never started. Re-run with a higher cap or fewer `--configs`; never loosen a threshold.
- A live run writes `reports/step2_7_tier_eval.md` (fixture ids, counts and costs only) and one
  ledger per configuration under `logs/eval_step2_7/<run>/`. The dry run writes neither. A run over
  only some `--configs` overwrites that report (or use `--out`), so move the earlier one first:
  `reports/step2_7_tier_eval_run1.md` is the first sweep (three configurations, before rule 7 of
  the prompt stated the summary word range).
- The configuration that runs first pays the one cache write and later ones read it, even at
  another effort, so read a cost gap of a few percent between configurations as order, not merit.
- The pass thresholds (including a mean cost ceiling of $0.12 per passing resume) are pinned in
  `tailoring/tailor_eval.py` and `tests/test_tailoring_eval.py`.
  `--refresh-golden-facts` rebuilds `tests/fixtures/tailoring_golden/facts.golden.json` after a
  parser or fixture change.

## Scan before you commit

```bash
python3 scripts/check_public_data.py --repo-root .   # tracked files only, so `git add` new files first
git config core.hooksPath .githooks                  # run the scan before every commit (once per clone)
```

Besides emails, phone numbers and credential shapes, the scan checks personal terms (your name, past
employers) from a git-ignored `public-scrub-terms.local.txt` in the repository root, one per line;
blank lines and `#` comments are skipped.

- A plain line matches anywhere, even inside a longer word, so a short term causes false alarms.
- Write such a term as `word:<term>` to match it only as a whole word, in any case.
- A finding names a term by its number in the file, never by its text.
- The scan fails if the terms file is tracked, and warns when no term is configured, because then
  names and employers are not checked.

## Notes

- A stale `ANTHROPIC_API_KEY` exported in your shell silently overrides `.env`. The CLI prints a
  warning when it sees one. Run `env -u ANTHROPIC_API_KEY python3 tailor_resume.py ...` to use the file.
- Output files are named after the company and the job title when you pass `--job-record`, or the
  posting file's name when the CLI extracts the record itself (the paths are checked before any
  money is spent, which is before the title is known).
- Jobs with no bullet from the model are left out of the resume (they are listed in the `.json`).
