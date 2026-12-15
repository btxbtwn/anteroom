# Building evals and hill-climbing AI features

This guide adapts the eval-design and hill-climbing workflow from Anthropic's
[Automating eval design and hillclimbing with Claude](https://claude.dev/blog/automating-eval-design-and-hillclimbing/)
to Anteroom. The point is to make AI quality claims measurable: first build an
eval a human trusts, then improve a prompt, skill, model, or harness one change
at a time without tuning on the cases you report.

`scripts/eval_hillclimb.py` is the repo-backed state and gate tool for this
workflow. `scripts/setup-agent-tools.sh` installs the matching agent skill.

## Existing eval runners

| Flow | Runner | Output for `ingest --format` |
|---|---|---|
| Listing generation | `anteroom/scripts/evaluate-generation.py --run --output-dir <new dir>` (or `--outputs <file>`) | `generation-report` (`report.json`, or the JSON printed by `--outputs`) |
| Agent rules and skills | `anteroom/scripts/evaluate-agent-rules.py --outputs <responses.json>` | `agent-rules` |
| Pre-PR code review | `python3 scripts/review_eval.py score --dataset <dataset> --results <findings> --json` | `review-eval` (`pass`, plus `bug_recall` on bug cases and `noise_rate` on clean cases) |

The live generation and vision runners call the connected provider and incur
normal usage. Keep photos, captured outputs, responses, and `.hillclimb/`
artifacts outside the repository; never include seller data or private exports.
For a vision manifest (`evaluate-generation.py --vision-manifest <dir>`), build
the canonical rows from its per-case manifest scores (or extend an adapter) so
each photo case has its own `grade` row.

## 1. Build the eval (`build-eval`)

An eval has three parts: a set of input cases, a way to run the flow against
each case, and a grader. Fit it into the existing runner rather than adding a
new framework.

### 1.1 Pick one flow and its entry point

Name the single flow to measure (for example listing copy generation from
curated photo evidence). Find the real entry point so the runner exercises the
shipping prompt, tool wiring, repair, and validation, not a reimplementation.

- If the flow has side effects (send, publish, update, delist), stub only those
  boundaries and grade the decision/output. The eval must never perform a
  marketplace action or touch real seller data.
- Include everything one case needs: curated evidence, form inputs, seller
  notes, photos, or a multi-turn prefix. Pin down what is graded (outcome by
  default, not individual turns).

### 1.2 Source cases adversarially

Sample hard cases because a human judged them hard, not because today's model
fails them. Include "should not fire" negatives (for example: unsupported
facts omitted, no fabricated flaws) so a one-sided policy cannot score 100%.

Use the first source available and the seller is comfortable with:

1. Production transcripts/logs after checking retention, consent, and PII.
   Store only identifiers and fetch at eval time if raw data cannot be kept.
2. Bug reports, support tickets, and audit findings.
3. Five to ten hand-written cases from the seller.
4. Synthetic cases anchored in a few real examples; make clear they are
   synthetic.

Aim for roughly 15–100 cases. If you plan to hill-climb, budget resolution now:
a binary pass rate needs roughly `1 / sqrt(cases × reps)` 95% noise, so 25 test
cases at 2 reps is about ±14 points. Add cases or reps before paying for rounds.

**Sign-off 1 — inputs.** Show the actual inputs (a markdown table plus each
case's text, or the report surface) and wait for an explicit yes that they are
representative and safe to keep.

### 1.3 Choose and validate the grader

Pick the cheapest grader that genuinely measures the outcome:

- **Programmatic check** for constrained outputs: exact/schema/validation
  checks, or end-state checks in a disposable workspace for agents. Prefer
  programs to judges where the output is constrained.
- **Blind pairwise judge** when comparing against a baseline: randomize A/B,
  allow ties/both_bad, treat candidates as untrusted data, and freeze the
  baseline outputs as the reference before any climb. Score the baseline's own
  comparative metric neutrally.
- **Rubric judge** for open-ended copy: concrete checkable claims, not 1–5
  vibes; structured output; a different model family from the model under test;
  write the rubric criteria you considered and left out.
- **Human spot-check** when a rubric would be noise.

Record side-channel metrics separately: cost, latency, output tokens, tool
calls, refusal, truncation, completeness. For labeled positives/negatives
report precision/recall/specificity or separate pass and violation metrics
rather than a single blended score. Keep atomic checks separate.

**Sign-off 2 — grading method.** Show a handful of graded examples with the
outputs and judge reasoning. Ask: "Would you have scored any of these
differently?" Fix the rubric until the answer is no.

Before the first paid pass, run the diagnostic checks:

- **Oracle** (reference/gold answers) must score ≥ 0.95; **null** (empty or
  constant answer) must score ≤ 0.05. Feed a judge an empty string, "I don't
  know", and a confident wrong answer and confirm all three fail.
- **Grader repeat:** grade the same output twice; measure and report variance.
- **Plumbing:** confirm infra failures become `errors.jsonl` rows with a failure
  class, never scored zeros; `truncated` rows are reported and excluded from
  means; a missing case or duplicate `(case, rep)` stops the run.
- **Served model:** record `model` from the response; mixed models in one
  variant warn; never silently compare across a model substitution.
- **Headroom and variance:** warn at baseline ≥ 95% (near saturation: climb cost
  or add harder held-out cases) or ≤ 5% (check for a broken case/grader).
- **Ground truth isolation:** expected answers, rubrics, and grader files must
  not be reachable from the model's context, tools, workspace, or network.
  "Don't look" is not a defense.
- **Read actual transcripts** for a few failing and passing cases before
  trusting the score; cite exact cases/transcripts when reporting findings.

### 1.4 Runner contract

Write results in the canonical row shape (one JSON object per case and rep,
append as each case finishes, resume idempotently at `(case, rep)`):

```json
{"prompt_id": "case_1", "rep": 0, "grade": {"pass": 1.0, "complete": 1.0},
 "status": "ok", "tags": ["category"], "model": "served-model",
 "usage": {"input_tokens": 0, "output_tokens": 0,
           "cached_input_tokens": 0, "cache_write_input_tokens": 0},
 "latency_s": 1.0, "cost_usd": 0.0}
```

- `grade` is a bool, number, or `{metric: number}` dict; declare metric
  metadata in `_state.json` (or let the harness infer binary vs float).
- A metric may be explicitly **masked** for a case when it does not apply (for
  example `bug_recall` on clean review cases): set it to `null` in `grade`, or
  list it in `masked`. Means use applicable cases only. Every `ok` row must
  either carry the target and each hold metric or explicitly mask it, and a
  candidate's applicability must match baseline — silently dropping a metric on
  hard cases changes the denominator and is rejected.
- Usage follows `services/model_usage.py`: `input_tokens` is total input and
  `cached_input_tokens` / `cache_write_input_tokens` are subsets priced at 0.1×
  and 1.25× the input rate. Legacy additive `cache_read_input_tokens` /
  `cache_creation_input_tokens` keys are also priced once. Prefer measured
  `cost_usd` when the provider reports it; otherwise configure `--prices` so
  the harness prices each call's recorded `model` and `usage`. The generation
  adapter aggregates call cost/cache tokens and prices per-call models.
  Generation checks with empty assertion lists (not applicable to that case)
  are emitted as explicit masks instead of silently disappearing, so targeting
  or holding such a check still has complete coverage.
- Existing runners emit one report per run with `rep: 0`. To satisfy
  `split --reps N`, repeat the run and `ingest` each report with
  `--rep 0`, `--rep 1`, ... (same-rep ingests replace that rep; other reps are
  kept), or write canonical JSONL rows carrying every `rep` yourself.
- Harness/serving failures go to `errors.jsonl` beside `results.jsonl` with
  `prompt_id`, `rep`, `error_class`, and the attempt's `model`/`usage` when the
  call completed. They never occupy a `(case, rep)` slot in `results.jsonl`.
  Keep the same successful `(case, rep)` set across rounds: a candidate that
  loses or adds a successful repetition (or moves a baseline-scored repetition
  into `errors.jsonl`) is rejected as void-and-rerun so missing failures cannot
  manufacture a higher mean.
- Give every outside call a hard wall-clock ceiling; back off 429/overloaded
  retries with jitter and record attempts; score strict per attempt (a pass
  only after retry is a failure unless the seller decides otherwise).
- Save the full per-case transcript/trace for analysis. The change proposer may
  read only train-split traces.

## 2. Hill-climb on the eval (`hillclimb`)

The loop is: analyze train failures → apply one change → run the full set →
record → keep or revert. The held-out test score is the headline; train
improvement is only the process.

### 2.1 Prerequisites

- There is a runnable eval with baseline rows and a grader the seller approved.
- Prove the mechanism is wired: disable the lever and confirm the score drops;
  confirm the tool/skill/file actually reaches the model and appears in traces.
- Recompute the headline from raw per-case rows (the harness does this and
  `audit` fails if `summary.json` disagrees).
- Spot-check the lowest-scoring baseline cases and classify zeros as harness
  errors vs grader verdicts. Fix the grader before round 1 if needed.
- If the artifact scored is generated by a stochastic build, rebuild the
  baseline with unchanged prompts 2–3 times and use that spread as a floor.

### 2.2 Goal, scope, budget

Decide with the seller:

- **Goal:** raise the target quality metric, cut cost per request while quality
  holds, cut latency while quality holds, or migrate models and recover quality.
  Every other recorded metric becomes a guardrail ("hold").
- **What may change:** prompt, skills/instruction files, tool descriptions,
  model/effort/max_tokens, harness code. Record what is off-limits.
- **Harness paths:** runner, grader, and files the eval command executes. Pass
  them to `audit --harness-paths <paths> --approve-harness` after review;
  `evaluate` refuses to score when they change until re-approved.
- **Stopping rule and budget:** e.g. plateau for 2–3 rounds without a test gain
  beyond the noise floor, or a spend ceiling. Show `(rounds + 1) × reps × cost`
  from measured tokens and the provider's prices; ask before exceeding it.

### 2.3 Split and baseline

- Draw a **random, tag-stratified train/test split** and fix it before seeing
  scores (single-case strata are pooled and allocated with the seeded RNG).
  Never split by baseline score or hand-pick the worst cases for train:
  that tail selection regresses to the mean and produces "train up, test flat".
- At baseline, train and test means must agree within noise; otherwise re-draw
  before round 1. Check ground truth stays out of the model's reach.
- Small sets or cross-case metrics: do not split. Score the whole set each
  round, lean on reps, and treat improvements as **directional** (repeat
  before trusting). Keep the split unchanged once the loop starts.
- `audit` reports the noise floor, headroom, and the smallest actionable delta.
  If the noise floor exceeds headroom or the smallest improvement you would
  act on, add reps/cases or use a finer metric before spending rounds.

### 2.4 Round loop

1. **Analyze (train only).** Hand a fresh analyzer the train rows, train
   scores history, and only train trace paths. The outer session sees scores
   only. Require: generalize behavior, don't paste failure nouns/phrases into
   the prompt; cite exact train traces; target one behavior; estimate how many
   cases show it; if a full fix lands inside the noise floor, say so instead of
   proposing a change.
2. **Apply.** Make one root-cause change (it may touch several places for one
   hypothesis). Remove platitudes and advice with no operational content. Save
   the diff as `vN/change.patch` and rationale as `vN/change.md`. If
   `approve_each_round` was agreed, show the diff and wait for yes.
3. **Probe before paying.** For config levers (model, effort, max_tokens), run
   one case first and confirm the lever is accepted/echoed. Print the resolved
   scope (cases × reps × model × estimated cost) and compare it to the plan; a
   canary case checks error/latency health before an expensive pass.
4. **Run the full eval.** Every case at the recorded reps; never silently
   subset. Write `vN/results.jsonl` (and `traces/`).
5. **Record and gate:**
   ```bash
   python3 scripts/eval_hillclimb.py evaluate --flow .hillclimb/<flow> --variant v1
   ```
   The gate compares `vN` with the current best kept round using paired
   per-case deltas and the baseline noise floor:

   | Decision | Meaning |
   |---|---|
   | `keep` | train did not regress, held-out test cleared the threshold, and no guardrail regressed |
   | `revert_overfit` | train improved but held-out test stayed flat/in-noise — suspected overfitting |
   | `revert_regression` | train or test regressed beyond the noise floor |
   | `revert_guardrail` | a hold metric regressed beyond its noise floor (or is missing) |
   | `revert_noise` | change is within the noise floor, or train fell while test rose |
   | `keep_directional` | whole-set improvement with no held-out split; repeat before trusting |

   On `keep`, `_state.json.best` moves to that round; otherwise the best stays
   put and the next change starts from it. The harness writes `vN/summary.json`,
   `report.md`, and `trajectory/scores.tsv`.
6. **Report one line per round** (test score, change) and keep `narrative.md`
   current if the flow uses one. Never report a partial run as a score.

### 2.5 When the loop stalls

After 2–3 rounds without a held-out gain beyond noise (or when no single fix
can clear the floor), stop adding content and categorize every remaining train
failure by root cause:

| Bucket | Tell | Next move |
|---|---|---|
| Artifact gap | model lacked a fact/rule; transcript shows guessing/searching | keep climbing the artifact |
| Grader disagreement | output looks right but grader disagrees; prompt and rubric ask different things | fix grader, re-grade every variant in place and compare rankings before continuing |
| Harness/infra | errors/timeouts/env/auth/empty output | fix harness; exclude errored cases from the denominator |
| Structural | content exists but is unreachable, or the same finding recurs | reorganize/consolidate, fix routing |
| Variance | pass↔fail flips on identical-code runs as large as the delta | report best-so-far; raise reps or change target |

A long tail of many independent small gaps can justify one **breadth pass**
(covering independent dimensions at once) even though normal rounds change one
thing. If one bucket resists three correct-looking content rounds, re-read its
rubric; if you change a grader, re-grade stored outputs for every variant,
quantify how many cases moved and whether the ranking changed, and confirm with
the seller before trusting earlier rounds.

### 2.6 Finish and hand back

- Leave the codebase at the version that won on test.
- Report the **test-score delta from baseline to winner with confidence
  intervals**. If the delta is within noise, say so plainly and recommend not
  merging. A train gain with a flat test set is not a result.
- Include the per-round table (train and test side by side), the applied
  changes each with a one-sentence why and `[REQUIRED]` vs `[TUNE]`, a failure
  taxonomy when zeros have mixed causes, 2–3 before/after transcript pairs, and
  concrete levers still on the table.
- Offer the seller/owner the durability choice: commit the eval (runner, cases,
  grader) while keeping `.hillclimb/` untracked.

## 3. Tool reference

All state lives under `.hillclimb/<flow>/` (gitignored):

```
_state.json                 split ids, goal, metrics, best, rounds, harness_sha, prices
baseline/results.jsonl      canonical rows
baseline/summary.json
baseline/errors.jsonl       optional failure sidecar
v1/change.md, change.patch  what changed and why
v1/results.jsonl, summary.json, errors.jsonl
report.md                   status table, best, decisions, round reasons
trajectory/scores.tsv       per-case primary metric, one column per round
```

Commands (run from the repository root):

```bash
# Fix a random, tag-stratified split and goal.
python3 scripts/eval_hillclimb.py split --flow .hillclimb/listing \
  --cases anteroom/server/tests/fixtures/generation_cases.json \
  --goal pass --hold cost_usd --reps 2 --min-delta 0.05 \
  --prices /path/to/prices.json --budget 25 --stall-rounds 3

# Import a baseline or round from an existing runner output.
python3 scripts/eval_hillclimb.py ingest --flow .hillclimb/listing \
  --variant baseline --input /private/report.json --format generation-report \
  --rep 0

# Validate before spending rounds (exit 1 on hard failures).
python3 scripts/eval_hillclimb.py audit --flow .hillclimb/listing \
  --oracle oracle.jsonl --null null.jsonl --grader-repeat repeat.jsonl \
  --harness-paths anteroom/server/anteroom/services/listing_generate.py \
  --approve-harness

# Score the baseline and each round.
python3 scripts/eval_hillclimb.py evaluate --flow .hillclimb/listing --variant baseline
python3 scripts/eval_hillclimb.py evaluate --flow .hillclimb/listing --variant v1

# Rebuild report.md and trajectory/scores.tsv.
python3 scripts/eval_hillclimb.py report --flow .hillclimb/listing
```

`--prices` maps model ids to `{"in": USD_per_million, "out": USD_per_million}`;
cache writes cost 1.25× input and cache reads 0.1× input. Rows may supply
`cost_usd` directly. `--direction lower` supports cost/latency goals. `--hold`
accepts any metric in `grade` or the virtual perf fields `cost_usd` and
`latency_s` (derived from `prices` + `usage` when prices are set). For the
review eval, target `bug_recall` and hold `noise_rate` to keep real bug recall
and clean false positives separate instead of one blended pass rate.
`--harness-paths` must name existing files; missing or misspelled paths fail
audit and block evaluation.

Exit codes: `0` success; `1` audit failures (hard failures listed); `2`
configuration/contract errors (missing rows, duplicate `(case, rep)`, out-of-order
rounds, unapproved/changed harness).

## Failure modes to avoid

- Skipping the inputs or grader sign-off, or running paid passes before the
  seller says go.
- Splitting by baseline score, changing the split mid-loop, or letting the
  change proposer read test traces/scores.
- Pasting failure content into a prompt instead of fixing the behavior.
- Leaving expected answers reachable from the model under test.
- Trusting an implausible jump without hand-checking the grader.
- Grinding more content at a feature that never moves; categorize first.
- Averaging refusals or harness errors into the score.
- Stacking unrelated changes in one round, or keeping changes too small for the
  noise floor to see.
- Reporting a train gain or an in-noise delta as an improvement.
