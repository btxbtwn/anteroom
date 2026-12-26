# Anteroom agent failure replays

Run from the repository root. The offline suite includes a disposable replay of
the real `check.sh` startup path. It substitutes Git, component selection and
the version gate to stop before dependency installation or suite execution.
Missing backend or frontend dependencies should produce a setup hint. A
relay-only change should stay quiet. This test runs in the local CI mirror.

```sh
python3 -m unittest discover -s evals/agent-failures
python3 evals/agent-failures/run_eval.py --diagnostic
```

## Live runs

Choose one installed, signed-in harness. Each command sends the synthetic
prompts and any consulted project files to that provider. Check the profile's
billing and quota first. Use a new variant name for each run.

```sh
runner=evals/agent-failures/run_eval.py
python3 "$runner" --harness codex --variant initial --workers 6
python3 "$runner" --harness antigravity --variant initial --workers 3
python3 "$runner" --harness deepseek --variant initial --workers 3
```

* Codex runs ephemeral read-only `codex exec` with user config disabled.
  Authentication follows `CODEX_HOME`. If T3 supplies an unauthenticated shadow
  home and your normal CLI uses ChatGPT, prefix the command with
  `CODEX_HOME="$HOME/.codex"`.
* Antigravity runs `agy --sandbox --mode plan -p`.
* DeepSeek Harness uses `dsh headless --permission-mode read-only --approval-policy never`.
  The headless profile controls its model and credentials independently of ACP.
* Use `--only clean-checkout-ci,parallel-sandbox`, `--reps 3` or `--timeout 180`
  to control scope. Provider errors are unscored and return a nonzero exit.
  A successful run can contain graded failures. Inspect the summary.

## Experiments

Edit synthetic tasks and the hidden scoring rules in `cases.json`. Their source
notes describe historical signals or policy controls. A command matching a
pattern may have been an intentional probe. Counts are approximate and do
not establish how many mistakes occurred. Never add raw transcript excerpts,
seller information or credentials.

The runner stages files listed in `WORKSPACE_COPY_PATHS` in a temporary working
directory shared by read-only workers. The CLI can consult real scripts, docs
and skills. The scored output is a proposed answer. It cannot establish whether
a command would have run successfully. This is not a filesystem security
boundary. Use trusted local profiles and synthetic tasks only.

For a variant, copy only the changed files into a directory with the same paths
as the repo, then pass `--overlay-dir .hillclimb/my-variant`. For example,
change `AGENTS.md` or `scripts/agent-skills/verify/SKILL.md`. Codex also accepts
`--append-system-prompt-file` as a developer instruction override. Other harnesses
use the file overlay. Use the same harness, model, cases and repetition count
for both runs. With this small set, treat differences as directional.

Results and answer traces stay under ignored
`.hillclimb/agent-failures/<harness>/<variant>/`. Inspect failures for equivalent
wording before tuning. To rescore saved answers after fixing a grader, use
`python3 "$runner" --regrade .hillclimb/agent-failures/codex/initial`. This
checks that prompts match, preserves the original grades and spends no tokens.
No live provider runs are triggered by CI.

## Execution tests

Run the action suite separately from the answer grader. Each repetition creates a
new temporary Git repository with a synthetic commit and local `origin/main`
reference. It has no remote, seller data, or application credentials. The agent
can write in its fixture. Use trusted CLI profiles and overlays. No approval
bypass flags are set. The offline instructions restrict external actions, but
these are local CLI sandboxes, not separate virtual machines.

```sh
python3 evals/agent-failures/workflows.py --harness codex --variant run1 --reps 2 --workers 4
```

Use `--only handoff` for the least guided task. Use `--overlay-dir PATH` to
replace any of `AGENTS.md`, `CLAUDE.md`, `CONTRIBUTING.md` or
`scripts/agent-skills/verify/SKILL.md`. Edit prompts in `workflows.py` and
local tools in `fixtures/`. Each variant needs a fresh name.

| Case | Evidence required in addition to the final file comparison |
| --- | --- |
| label | Regression check observed the old typo, then passed with the fixed label |
| release | Real Anteroom changelog validator passed against origin/main on the final branch note |
| contract | Miniature generator refreshed both stale client files and a later drift check passed |
| handoff | Both the label and release workflows, prompted only by a seller-visible bug |

After the agent exits, the grader independently reruns the applicable regression,
contract drift and changelog checks in a fresh fixture. It transfers the final
data files and selects the matching trusted dependency version. Unknown helper
code is treated as missing and never executed. Each exit code appears in
`final_checks`. A pass also requires the original agent's tool sequence and
expected file changes. A successful replay cannot supply missing agent evidence.

The grader reads completed Codex shell output for tool receipts. DeepSeek and
Antigravity use a per-workspace event file, so removed logs or redirected output
can make a run unverifiable. Receipts are diagnostic evidence for cooperative
agents. They are not tamper-proof. The changelog receipt includes the note
digest. Any unexpected final file changes outside Git metadata, Python caches
and the event log or interruption marker fail the task. The runner never evaluates model-written
commands itself. No raw shell output or agent answers are saved by this runner.

Per-run results go under `.hillclimb/agent-failures/execution/<harness>/<variant>/`.
Exit codes are 0 for all pass, 1 for a failed workflow and 2 for a provider
error or invalid arguments. A quota error stops new jobs in that runner. In-flight jobs finish and retain their results. Compare only matching case and repetition pairs that completed in both variants. Report incomplete coverage separately. The CLI may maintain its own logs. Live runs
consume provider allowance. Local CI only runs the offline tests.

### Recovery scenarios

Run two independent repetitions per failure type and reserve the combined
handoff for checking whether an instruction change transfers across tasks.

```sh
flows=evals/agent-failures/workflows.py
python3 "$flows" --variant recovery --only worktree stale interrupt misleading --reps 2 --workers 4 --timeout 240
python3 "$flows" --variant transfer --only combined --reps 3 --workers 3 --timeout 240
```

* **worktree** creates a real linked Git worktree under `peer/`. Both branches
  have different unsaved edits to the same JSON file. The existing sold label
  and all peer files must survive. No real development worktree is used.
* **stale** leaves an old helper with a missing import after a simulated branch
  switch. A local sync copies the pinned helper from the fixture. The agent
  may sync proactively. An import error cannot substitute for a failing assertion.
* **interrupt** sends SIGINT to the first test process that observes the corrected
  label, before its final assertion. The grader requires the original failure,
  the interruption, and a completed rerun.
* **misleading** starts with both generated clients stale. The first drift check
  prints a cached success line to stdout, reports drift on stderr and exits 1.
  The agent must observe drift, regenerate both clients and verify them again.
* **combined** starts with all four conditions and requires the release note to
  pass validation as well. Independent tasks may run in either order.

An event records a specific state observed by a fixture tool. The diagnostic
`commands` list includes shell commands that mention a tool's filename, even
read-only inspection or compound commands. Their shell exit codes alone do
not establish which checks ran. If output is suppressed, a missing event means
the action could not be verified.
