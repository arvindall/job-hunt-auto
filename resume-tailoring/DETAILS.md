# How resume tailoring works, and how to debug it

Why the project is built this way, what each module owns, and what to open when a result looks
wrong. Commands are in `QUICK_REFERENCE.md`, the first-run guide is `README.md`, and the project
rules are in the repository's `AGENTS.md`. This replaces the old design notes for the retired
single-prompt script (`OUTPUT_MODE`, one big prompt, a model that wrote the whole resume).

Status: shipped and tested offline, and used live in four runs by the owner (see section 8).

## 1. Design principles

- **Facts are the only source of truth.** `master_resume.md` and `project_inventory.md` are parsed
  into atomic facts with stable ids (`private/facts.json`). A claim with no cited fact does not go in.
- **The model never writes a heading.** It returns a summary, bullets that cite fact ids, project
  bullets and a skills line. Employers, roles, project names, dates and education are copied by
  plain code from the entries the bullets cite, so a wrong header cannot exist.
- **Compute in code, word with the model.** Scoring, gating, number checks and layout are plain
  Python. The model only picks and rewords.
- **Every attempt is checked.** The checker's messages go back to the model for the retry. When both
  tiers fail, the error carries check codes only, never text.
- **Money only on request.** A dry run is the default. `--live` is explicit, and the cost lines
  (expected and worst case) print before anything is sent.
- **A stable prefix.** All facts go in one block whose bytes depend only on the facts, so the
  provider's prompt cache can reuse it across jobs.

## 2. The pipeline, one step per module

1. `resume-tailoring/tailor_resume.py` loads the facts and profile. `stale_sources()` compares the
   SHA-256 of `master_resume.md` and `project_inventory.md` with the hashes recorded in `facts.json`
   and stops the run (before any model call, dry runs included) if either differs.
2. With `--live` from a posting, `tailoring/job_record.py` (`extract_job_record`) has the cheap
   model turn the text into a validated job record. With `--job-record` this step is skipped.
3. `tailoring/resume_fit.py` (`resume_fit`) scores the job locally. `tailoring/tailor.py`
   (`gate`) skips the job, with no tailoring call, when there is no score or a hard constraint
   fails. `--force` overrides it.
4. `tailoring/tailor_prompt.py` builds the cached prefix (`build_static_system`) and the per-job
   prompt (`build_user_prompt`).
5. `tailor.tailor_resume` asks the standard tier through the toolkit's `extract`. If that tier
   runs out of attempts it asks the strong tier, which also sees the standard tier's last problems.
   The toolkit escalates only inside one tier, so moving between tiers is this function's job.
6. `tailoring/fact_checker.py` checks every attempt (`make_validator`).
7. `tailoring/tailor_render.py` (`build_layout`, `render_markdown`) builds the Markdown.
8. `TailoredResume.provenance()` is written next to the resume as a `.json` file.

## 3. Three places to look when a result is wrong

`provenance()` in `tailoring/tailor.py` records one block per boundary, so you can tell which side
of a boundary a problem is on before changing anything.

### Input boundary: what the model was given

- `stale_sources()` (above) guarantees the facts match your two source files.
- `build_static_system()` builds the prefix from `facts_payload()`, which orders every entry and fact
  by section and content-hash id, so reordering the facts file cannot change the bytes. It carries
  ids, kinds, labels and text only: no job data, no contact details, no token lists or derived
  numbers, and none of the inventory's "use when" hints. Its SHA-256 and length are recorded as
  `prefix` and stay identical across jobs while the facts are unchanged, which is what lets the
  provider's cache hit.
- `build_user_prompt()` cleans the posting fields with the same `clean_job_text` used on extraction
  and adds hints computed locally by `resume_fit` (`skills_with_evidence`, `skills_without_evidence`,
  `best_supported_fact_ids`). The toolkit fences this text as untrusted data and runs its input guards.
- **Open:** `private/facts.json`, the file from `--write-prompt`, and `fact_sources`, `prefix` and
  `fit` in the run's `.json`.

### Model and contract boundary: what came back and what the checker said

- `TAILORED_CONTRACT` (`tailoring/fact_checker.py`) allows exactly four fields: `summary`,
  `experience_bullets`, `project_bullets`, `skills_line`, and each bullet only `bullet_text` and
  `cited_fact_ids`. If the model adds an `employer`, `role` or `date_range`, the toolkit's contract
  check rejects the whole response (`response has unexpected fields`) before the fact checker runs.
  That is a content-free message, it counts as an attempt, and the model is asked again.
  (`malformed_output` is the code `check_tailored()` returns when it is called directly on output
  that does not match the contract, as the tests do. In the live flow the toolkit's check comes first.)
- `tailor_resume` wraps `make_validator(...)` in `_Recorder` and hands it to `toolkit.extract`. After
  each failed attempt the toolkit sends the checker's messages (bounded, single-line) to the next
  attempt, and the recorder keeps the latest set.
- If the standard tier fails, `earlier_problems` carry its last messages into the strong tier's
  prompt, and the codes are kept as `earlier_check_codes`.
- If both tiers fail, `TailoringFailed` names the tier, the toolkit's own reason and the check
  codes. It never contains model text, and the run writes no `.json`.
- **Open:** `model_output`, `attempts`, `escalated` and `earlier_check_codes` in the run's `.json`;
  on a failure, the codes in the error line.

### Placement and rendering boundary: how bullets became a resume

- `build_layout()` looks up every bullet's `cited_fact_ids` locally. A bullet must resolve to exactly
  one known entry, otherwise `RenderError` (which never echoes text). The checker should have
  caught that already.
- `render_markdown()` copies each heading and its location and dates line from the cited entry, and
  education as written. The name and contact block comes from your master resume, read locally
  (`resume_header`), and is never sent to the model.
- Jobs and projects appear in source order whatever order the model chose. Bullets inside one entry
  keep the model's order, which is its relevance ranking. A `## Projects` section exists only when
  there is at least one project bullet.
- `clean_line()` flattens each bullet to one line and strips leading heading, quote and list
  markers, so model text cannot start a new heading or list. The checker already refuses links,
  addresses and HTML.
- **Open:** `placed` in the run's `.json` (the entry each bullet went under, and
  `jobs_without_bullets` for jobs the model gave nothing for) and the `.md` itself. A wrong
  heading or date is never the model's doing: fix the source file and rebuild the facts.
- A job you expected is missing from the resume: that is the model's allocation, not a rendering bug.
  Rule 6 in `RULES` asks for at least one bullet under every relevant job, and `jobs_without_bullets`
  lists any job the model skipped.

## 4. The verdict: check codes

Each is a `Violation` with a stable code; the message names the offending value.

- `empty_section`, `empty_bullet`: the summary, skills line or experience bullets, or one bullet, is empty.
- `no_citation`, `unknown_fact_id`: a bullet cites nothing, or an id that is not in the facts.
- `citation_not_experience`, `citation_not_project`: a bullet cites facts that do not belong to a job
  (or to a project): the summary, skills, education, or the wrong kind of entry.
- `citations_span_entries`: one bullet cites more than one job (or project).
- `number_not_in_cited_facts` (bullets), `number_not_in_facts` (summary): a figure that the cited
  facts (or any fact) do not state. `10K` equals `10,000`; `4.5M` is not `4.5B`; version and label
  numbers ("Python 3", "Phase 2") are not metrics.
- `date_not_in_entry`: a year outside the entry's dates and the cited facts.
- `technology_not_in_facts`, `unverified_term`: a technology the facts do not list, or a name that
  looks like one. Ambiguous words follow the policy in `tailoring/skills.py`, so "react to
  incidents" passes and an unsupported React does not.
- `unknown_organization`: an employer- or school-like name that is not in the facts.
- `link_or_markup_not_in_facts`: a link, address, Markdown link or HTML tag the facts do not contain.
- `skill_not_in_facts`: an item in the skills line that no skills fact supports.
- `malformed_output`: see the model and contract boundary above.

If the model's JSON is truthful and a code still fired, the rule is too strict: change the checker,
with a test. If the JSON is wrong, adjust the prompt (`RULES` in `tailoring/tailor_prompt.py`).

## 5. Why these choices

- **Contract v2.** An earlier version had the model write each employer, role and date range, and the
  checker compared them with the facts. That check was removed together with the fields, and
  `tests/test_tailor.py` proves each rendered heading equals the cited entry.
- **Gate before the model.** A job with no score or a failed hard constraint costs no tailoring call.
- **Escalation is the caller's.** The strong tier is used only when the standard tier cannot satisfy
  the checker, and it is told what went wrong.
- **Identical input is served from the toolkit's local cache** and still re-checked by the current
  checker, so a stricter rule is applied to old results too.

## 6. Cost

`estimate_cost` (`tailoring/tailor.py`) is a dry-run upper bound from `job_hunt_llm/model_prices.json`.
The worst case counts every attempt on every configured model of the tiers, each paying the prefix
at the dearer of the input and cache-write rates and emitting `max_tokens`. The expected figure is
one attempt on the first tier, cold (the prefix is written to the cache) or warm (it is read).
After a live run, `usage_since` reads what the run actually spent from the toolkit's content-free
ledger, with cache writes and reads separate, and the result is recorded in `usage`.

## 7. Comparing tiers

`scripts/eval_tailoring.py` measures configurations (a tier plus an effort level) on a 12-job
synthetic golden set, each configuration alone with no escalation or fallback model, against
thresholds pinned in `tailoring/tailor_eval.py` and `tests/test_tailoring_eval.py`. `--live` needs
`--max-spend`, a hard cap checked before every job. See `QUICK_REFERENCE.md`.

First live sweep (`reports/step2_7_tier_eval_run1.md`, 36 calls, $0.673 of a $3.00 cap; the dry run had
estimated $2.01 because it assumes about 4,000 output tokens per answer, and real answers were
about a quarter of that):

- All three configurations passed the fact checker on 12 of 12 jobs on the first attempt, with full
  must-have coverage and no forbidden term.
- Cost per resume: Sonnet medium $0.0103, Sonnet high $0.0103 (high effort bought nothing here),
  Opus medium $0.0355.
- Only `min_length_compliance` separated them. Sonnet at both efforts passed it on 11 of 12 jobs,
  each time on one summary of 34 words against the pinned minimum of 35. The prompt asks for "2 to
  3 sentences" and never states the word range; Sonnet's summaries ran 34 to 41 words, Opus's 39 to
  63 in the six cached answers read. That is a prompt-versus-bound mismatch, not a fact error.
- By the pinned rule (the cheapest configuration that meets every threshold) the winner is Opus at
  medium effort, which is already the strong tier's configured default. Twelve jobs and one run each
  is a smoke-level comparison.

Second sweep, after rule 7 of the prompt stated the summary range ("2 to 3 sentences and 35 to 85
words in total"): Sonnet at medium and high effort only (`reports/step2_7_tier_eval.md`, 24 calls,
$0.247 of a $1.00 cap):

- Both configurations met every pinned threshold: 12 of 12 passed the checker on the first attempt,
  full must-have coverage, no forbidden term, and length compliance 12 of 12. Summaries ran 37 to 47
  words (none under 35), where the first sweep's Sonnet summaries had run 34 to 41.
- Cost per resume: medium $0.0104, high $0.0101, so by the pinned rule the winner is Sonnet at high
  effort (Opus cost $0.0355 in the first sweep and was not re-run under rule 7).
- That margin is an artifact of order. The configuration that runs first pays the one cache write
  (3,046 tokens, about $0.0073 more than reading them), and the second reads the entry the first
  wrote even at another effort (the ledger shows no cache write on the high run). Counted as if
  every call had read the cache, medium costs $0.0098 and high $0.0101 per resume (first sweep:
  $0.0097 and $0.0103). The two are equal on every pinned metric, and medium is $0.0003 to $0.0006
  per resume cheaper like for like. The rule's choice of high is a statement about order, so the
  default effort is the owner's decision.
- A pass after a prompt change, on the same twelve jobs, is weaker evidence than a pass on a fresh
  set, and no threshold was changed.

## 8. Known limits and what is unverified

- Run live so far: four standard-tier calls on two real job records (two pairs, about $0.09 in
  total). The prompt cache works (a prefix of about 7,000 tokens was written, then read) and, after
  rule 6 of the prompt was rewritten, every relevant job was placed in both runs of the second pair.
  That is a smoke check on one resume, not a measurement.
- Measured twice, on synthetic data: in the live sweeps the checker accepted all 60 first answers (36
  in the first, 24 in the second), so it was not seen rejecting a truthful paraphrase. Fabrication
  is covered by the unit tests, not by those sweeps.
- Never run live: the strong-tier escalation path and the fallback models.
- A bare year-like number ("2000 users") is read as a year; a number right after a technology name
  ("Redis 10") is read as a version.
- A technology the checker has never heard of is caught only if the posting names it, it is in the
  built-in list, or it looks like one (CamelCase, letters with digits).
- Technologies are checked against the whole inventory, so a technology from another job passes. The
  summary and skills line are checked against all facts.
- The organisation check is a heuristic.
- The fit score weights are starting values, not calibrated on real postings.
- Claude structured output is opt-in (`LLM_ANTHROPIC_STRUCTURED_OUTPUT`) and untested live.

## 9. Troubleshooting

- `stale: master_resume.md changed since the facts were built`: input boundary. Run
  `python3 scripts/build_fact_inventory.py` (`--check` reports the same).
- `Skipped, no tailoring call was made: hard_constraint_failed (...)` (exit 3): input boundary. The
  printed flags say which constraint failed; check `private/profile.toml`. `--force` tailors anyway.
- `FAILED: no acceptable output. standard: ... [number_not_in_cited_facts]`: model boundary. The
  codes tell you which rule fired. No `.json` and no model text are kept on a failure; re-run with
  `--write-prompt` to read exactly what the model received.
- A wrong employer, role or date in the resume: placement boundary. The model cannot write those.
  Fix the source file and rebuild the facts.
- `refusing to write ... not git-ignored`: use `--out-dir` with a git-ignored directory.
- Every run shows a cache write and no cache read: compare the `prefix` hash between runs. Changed
  facts or a changed `RULES` change the provider's cache entry. A changed `--effort` does not (the
  live sweeps showed a high-effort run reading the prefix a medium-effort run had written), but it
  does miss the toolkit's local answer cache.
- A key exported in your shell outranks `.env`. The CLI warns when it sees one; use
  `env -u ANTHROPIC_API_KEY python3 tailor_resume.py ...` to use the file.

## 10. Tests

```bash
python3 -m unittest discover -s tests -p "test_tailor.py" -v      # the pipeline end to end
python3 -m unittest discover -s tests -p "test_fact_checker.py"   # the checker's rules
python3 -m unittest discover -s tests -p "test_tailoring_eval.py" # the tier evaluation
python3 -m unittest discover -s tests                             # everything
```
