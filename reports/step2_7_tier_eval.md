# Tailoring tier evaluation (Step 2.7)

Golden jobs: 12 (4 exact_match, 4 adjacent_stack, 4 domain_strict_traps). Guard fixtures rejected offline: 1 of 1.
Provider calls: 24. Estimated cost: $0.246855.
Spend cap: $1.000000 (not reached).
Twelve jobs and one run each is a smoke-level comparison: a difference of one job is noise.

## Decision

Cheapest configuration that met every threshold: **sonnet-5.5-high** (standard tier, model claude-sonnet-5-5, effort high).
Set `LLM_STANDARD_MODEL=claude-sonnet-5-5` and `LLM_STANDARD_EFFORT=high` to make it the default.

## Pinned thresholds

- min_final_fact_pass_rate: 1
- min_first_pass_rate: 0.8333
- max_mean_attempts: 1.25
- min_must_have_coverage: 0.85
- min_length_compliance: 1
- max_mean_cost_per_pass_usd: 0.12
- max_forbidden_terms_found: 0

## sonnet-5.5-medium (standard tier, model claude-sonnet-5-5, effort medium)

Result: MEETS every threshold.
Passed 12 of 12; exact_match 4/4, adjacent_stack 4/4, domain_strict_traps 4/4.
Cost per passing resume: $0.010426; total $0.125118.
Project bullets used where expected: 3 of 3 (informational, not pinned).

Checks:
- PASS min_final_fact_pass_rate: 1 (required >= 1)
- PASS min_first_pass_rate: 1 (required >= 0.8333)
- PASS max_mean_attempts: 1 (required <= 1.25)
- PASS min_must_have_coverage: 1 (required >= 0.85)
- PASS min_length_compliance: 1 (required >= 1)
- PASS max_mean_cost_per_pass_usd: 0.01043 (required <= 0.12)
- PASS max_forbidden_terms_found: 0 (required <= 0)

## sonnet-5.5-high (standard tier, model claude-sonnet-5-5, effort high)

Result: MEETS every threshold.
Passed 12 of 12; exact_match 4/4, adjacent_stack 4/4, domain_strict_traps 4/4.
Cost per passing resume: $0.010145; total $0.121737.
Project bullets used where expected: 3 of 3 (informational, not pinned).

Checks:
- PASS min_final_fact_pass_rate: 1 (required >= 1)
- PASS min_first_pass_rate: 1 (required >= 0.8333)
- PASS max_mean_attempts: 1 (required <= 1.25)
- PASS min_must_have_coverage: 1 (required >= 0.85)
- PASS min_length_compliance: 1 (required >= 1)
- PASS max_mean_cost_per_pass_usd: 0.01014 (required <= 0.12)
- PASS max_forbidden_terms_found: 0 (required <= 0)
