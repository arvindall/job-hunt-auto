# Resume tailoring

Tailor a resume to one job without letting a model invent anything. Plain Python scores the fit,
a model only picks and words bullets from your verified facts, and plain Python checks every claim
and builds the headings, dates and education from your own files.

This replaces the old single-prompt guide (`OUTPUT_MODE`, `ANTHROPIC_MODEL`, a model that returned
a free-text resume). `tailor_resume.py` now runs on the shared toolkit (`job_hunt_llm/`) and is a
**dry run unless you pass `--live`**.

## Status

Shipped and tested offline with fake providers, and used live in four runs by the owner (two
pairs, standard tier, about $0.09 in total). Those runs showed that the prompt cache is hit (the first
call of a pair writes the prefix, the second reads it at the cache-read price) and that, once prompt
rule 6 asked for it, the model places bullets under every relevant job. The tier sweeps
(`scripts/eval_tailoring.py` on 12 synthetic jobs: 36 calls for $0.67, then 24 calls for $0.25)
found that the checker accepted every first answer (60 of 60). In the first sweep only Opus met
every pinned threshold, because Sonnet's summary was one word under the 35-word minimum on one job
per configuration; after prompt rule 7 stated the word range, both Sonnet efforts met them all, at
about $0.010 a resume against $0.036 for Opus. By the pinned rule the winner is Sonnet at high
effort, though medium is equal on every metric and slightly cheaper like for like (see
`DETAILS.md`, sections 7 and 8). Still unmeasured: results on real resumes beyond two jobs, and
the strong-tier escalation path.

## Public showcase boundary

Only the templates in `examples/` and `template/` are public. Keep the real `master_resume.md`,
`project_inventory.md`, `current_job.md`, archived job descriptions, generated outputs and `.env`
as ignored local files. Start by copying the example files to those local paths, then replace
placeholders with facts you can verify.

## How a resume is made

1. **Facts.** `python3 scripts/build_fact_inventory.py` turns `master_resume.md` and
   `project_inventory.md` into `private/facts.json`: atomic facts, each with a stable id. Lines the
   parser does not recognise are skipped and reported, never guessed. The CLI refuses to run if
   either source file changed since the facts were built.
2. **Job record.** With `--live`, the cheap model turns the posting into a validated record (every
   skill it lists must literally appear in the posting). Or pass `--job-record FILE` to skip this.
3. **Local fit and gate.** Plain code scores the job against your facts and checks hard
   constraints (work authorization for the country, work mode, seniority, blocklists). If there is
   no score or a hard constraint fails, the job is skipped with no tailoring call (exit 3), unless
   you pass `--force`.
4. **One cached prefix.** The rules plus every fact go in a single block whose bytes depend only on
   the facts, so the provider's prompt cache can reuse it for every job. It never contains the job,
   contact details or the inventory's "use when" hints.
5. **The model writes four things:** a summary, experience bullets and project bullets that each
   cite fact ids, and a skills line. The standard tier goes first; the strong tier runs only if the
   standard tier cannot satisfy the checker, and it is shown the problems that attempt had.
6. **The checker runs on every attempt** (`tailoring/fact_checker.py`). Its messages go back to the
   model for the retry. A bullet may cite facts of one job (or one project) only, every number must
   come from the cited facts, and technologies, organisations, years, links and markup must be
   supported by your facts.
7. **Plain code renders the resume.** Each heading, location and date line is copied from the entry
   the bullets cite, jobs and projects appear in source order, and education is copied as written.
   The model never writes an employer, role, project name, date or education line.
8. **Outputs** go to `outputs/` (git-ignored, mode 600): the Markdown resume and a `.json` record
   of what went in, what the model returned, how the bullets were placed and what it cost. The
   terminal gets paths and counts, not your resume.

## Files

Local only (git-ignored): `master_resume.md` (canonical facts), `project_inventory.md` (supporting
detail), `sample_tailored_resume_apple_backend.md` (style reference only, never a source of facts),
`current_job.md` (the active posting), `archive/`, `private/` (`facts.json`, `facts_review.md`,
`profile.toml`) and `outputs/`.

Tracked: `tailor_resume.py` (the CLI), `instructions.md` (tailoring policy), `CLAUDE.md`,
`examples/` and `template/` (placeholder templates).

## First run

```bash
python3 scripts/build_fact_inventory.py        # from the repo root; review private/facts_review.md once
cd resume-tailoring
python3 tailor_resume.py current_job.md        # dry run: sizes, hash, estimate; no model call
```

When the dry run looks right, `QUICK_REFERENCE.md` has the flags and the `--live` command. Live runs
spend money: the dry run prints the expected and worst-case cost first.

## Rules (do not weaken)

- `master_resume.md` and `project_inventory.md` are the only sources of facts.
- Never invent projects, technologies, metrics, team size, scope, ownership, work authorization or
  dates. If the posting asks for something with no supporting fact, it is a gap, not a bullet.
- Reorder, condense and emphasize existing evidence; keep employers and dates as the source gives
  them.
- Read every output against your master resume before it goes to anyone. The checker narrows the
  risk; it does not replace your review.

## Limits

The checker compares claims with your facts and nothing else. It cannot judge relevance or tone,
reads a bare year-like number ("2000 users") as a year, and catches a technology it has never heard
of only if the posting names it or it looks like one. `DETAILS.md` lists the limits and explains
how to debug a result. Rules for contributors are in the repository's `AGENTS.md`.
