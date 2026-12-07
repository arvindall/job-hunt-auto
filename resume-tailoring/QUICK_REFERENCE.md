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
| `--effort low|medium|high` | Reasoning effort for the tier(s) that run. It is part of the prompt-cache key, so change it on purpose. |

Exit codes: 0 done, 1 error or no acceptable output, 2 bad usage, 3 skipped by the local gate.

## When something looks wrong, look at three things

1. The input: `private/facts.json` (or the prompt file from `--write-prompt`).
2. The model's JSON: `model_output` in the run's `.json`.
3. The verdict: the violation codes in the error line (`number_not_in_cited_facts`,
   `technology_not_in_facts`, `citations_span_entries`, ...). If the model's JSON is truthful and a
   code still fired, the checker rule is too strict; if the JSON is wrong, adjust the prompt.

Run one module's tests instead of all of them:

```bash
python3 -m unittest discover -s tests -p "test_tailor.py" -v
```

## Notes

- A stale `ANTHROPIC_API_KEY` exported in your shell silently overrides `.env`. The CLI prints a
  warning when it sees one. Run `env -u ANTHROPIC_API_KEY python3 tailor_resume.py ...` to use the file.
- Output files are named after the company and the job title when you pass `--job-record`, or the
  posting file's name when the CLI extracts the record itself (the paths are checked before any
  money is spent, which is before the title is known).
- Jobs with no bullet from the model are left out of the resume (they are listed in the `.json`).
