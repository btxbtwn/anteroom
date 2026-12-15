---
name: eval-hillclimb
description: Build trustworthy evals and hill-climb AI features (prompts, skills, models, harness) in Anteroom — use when asked to "build an eval", "measure AI quality", "hillclimb", "improve my eval score", or to tune listing generation, photo analysis, agent rules, or review quality against measured results.
---

# Eval hill-climb

In the Anteroom checkout, read `docs/evals.md` before acting; it adapts
Anthropic's build-eval and hillclimb methodology to this repository. Use
`scripts/eval_hillclimb.py` for all state, splits, noise accounting, and
keep/revert decisions. Never improvise a substitute loop.

## Build eval (`build-eval`)

1. Pick **one** flow and its real entry point. Reuse the existing runner:
   `anteroom/scripts/evaluate-generation.py` (generation or vision),
   `anteroom/scripts/evaluate-agent-rules.py` (rules/skills), or
   `scripts/review_eval.py` (pre-PR review). Never touch real seller data or
   perform marketplace actions.
2. Source hard cases adversarially (human-judged hard, bug reports/tickets,
   5–10 hand-written, synthetic anchored on real examples; include negatives).
   Aim for 15–100 cases; budget resolution (`~1/sqrt(cases × reps)`) now if
   hill-climbing later.
3. Get explicit human sign-off on the **actual inputs** before building on
   them. Show the cases, not a summary.
4. Pick the cheapest valid grader (programmatic end-state/schema check, blind
   pairwise against frozen baseline, rubric judge with checkable claims, or
   human spot-check). The judge must not be the model under test. Show graded
   examples and get explicit sign-off on the **grading method**.
5. Validate before the first paid pass: oracle ≥ 0.95, null ≤ 0.05, grader
   repeated on the same output, infra failures in `errors.jsonl` not scored
   zeros, served model read from responses, ground truth unreachable from the
   model, headroom/noise checked, and read a sample of graded outputs.
6. Estimate time and cost from measured tokens/prices and ask before a paid
   full pass. Keep photos, outputs, and `.hillclimb/` outside the repository.

## Hill-climb (`hillclimb`)

1. Confirm a runnable eval exists; otherwise run the build-eval workflow first.
2. Agree with the user: the goal (raise metric, or cut cost/latency while
   quality holds), what may change, what is off-limits, the stopping rule, and
   the budget. Have them approve the harness paths (`audit --harness-paths ...
   --approve-harness`) after review.
3. Fix a random, tag-stratified train/test split with
   `python3 scripts/eval_hillclimb.py split ...` **before** looking at scores.
   Never split or select by baseline score. For small/cross-case evals use
   `--test-fraction 0` (whole set + reps, label improvements directional).
   Check baseline train/test means agree within noise.
4. Record baseline (`ingest --format ...`, then `evaluate --variant baseline`)
   and run `audit` with `--oracle`, `--null`, `--grader-repeat`, and harness
   approval. Fix hard failures before round 1.
5. Each round:
   - Give a fresh analyzer only **train** rows, train score history, and train
     trace paths. The outer session sees scores only — never open test traces
     for choosing a change.
   - Require one root-cause behavior change (generalize behavior; never paste
     failure nouns/phrases into the prompt), with cited train traces, saved as
     `vN/change.md` + `vN/change.patch`. Remove fluff. If any expected
     best-case gain is inside the noise floor, do not spend a round on it.
   - Probe a config lever on one case first; run the full set at the fixed
     reps; score every case strictly per attempt; count all usage in spend.
   - `python3 scripts/eval_hillclimb.py evaluate --flow .hillclimb/<flow>
     --variant vN` and obey its gate: keep only when held-out test improves
     beyond the noise floor without train/guardrail regression; revert
     overfitting (train up, test flat), regressions, and missing guardrails.
     Keep the code at the current best round.
6. If 2–3 rounds stall without a held-out gain, stop adding content and bucket
   remaining train failures by root cause (artifact gap, grader disagreement,
   harness/infra, structural, variance) before another round; re-grade stored
   outputs if a rubric changes and confirm with the user.
7. Report the **test-score delta vs baseline with confidence intervals** (say
   plainly when it is within noise and recommend against merging), the
   per-round train/test table, required vs tune changes, failure taxonomy,
   before/after transcript pairs, and concrete next levers. Leave the code at
   the winning version and offer whether to commit the eval.

## Tool quick reference

```bash
python3 scripts/eval_hillclimb.py split --flow .hillclimb/<flow> --cases <cases.json> \
  --goal <metric> [--direction lower] [--hold <metric,...>] --reps <R> \
  --min-delta <d> [--prices <prices.json>] [--budget <usd>] [--stall-rounds 3]
python3 scripts/eval_hillclimb.py ingest --flow .hillclimb/<flow> --variant baseline \
  --input <runner output> --format jsonl|generation-report|agent-rules|review-eval \
  [--cases <tags.json>] [--rep N]
python3 scripts/eval_hillclimb.py audit --flow .hillclimb/<flow> \
  [--oracle <jsonl>] [--null <jsonl>] [--grader-repeat <jsonl>] \
  [--harness-paths a.py,b.py --approve-harness]
python3 scripts/eval_hillclimb.py evaluate --flow .hillclimb/<flow> --variant baseline|vN
python3 scripts/eval_hillclimb.py report --flow .hillclimb/<flow>
```

Keep `.hillclimb/` untracked. Do not claim a model or prompt improved without
raw per-case results and a held-out test delta outside the noise floor.
When `--reps > 1`, repeat each single-run adapter output with `--rep 0`,
`--rep 1`, ...; canonical JSONL carries its own reps. Review-eval runs emit
`pass`, `bug_recall` (bug cases) and `noise_rate` (clean cases) as masked
metrics, so target `bug_recall` and hold `noise_rate` separately. Never drop a
metric on hard cases: every ok row must carry the target/hold metric or
explicitly mask it (same applicability as baseline), and every round must keep
the same successful `(case, rep)` set as baseline — changing repetition
coverage is rejected as void-and-rerun.
