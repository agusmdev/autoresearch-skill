# Autoresearch mechanics — deep reference

Read this when you need the precise semantics of the scripts, the JSONL format,
confidence scoring, backpressure checks, or how to resume a session. The SKILL.md
body covers the common path; this file is the source of truth for edge cases.

## The session files

All live in the working directory (the project root, or wherever the benchmark runs).
They are deliberately named `autoresearch.*` so the auto-revert never deletes them.

| File | Role |
|------|------|
| `autoresearch.md` | Living session doc — objective, metrics, scope, off-limits, constraints, "what's been tried". A fresh agent resumes from this alone. Update it as you learn. |
| `autoresearch.sh` | The benchmark. Prints `METRIC name=value` lines. Edit mid-loop to add signal. |
| `autoresearch.jsonl` | Append-only log. One `{"type":"config",...}` header per segment, then one line per run. The machine-readable history. |
| `autoresearch.checks.sh` | *(optional)* Correctness checks (tests/types/lint). Runs after a passing benchmark; failure blocks `keep`. |
| `autoresearch.ideas.md` | *(optional)* Backlog of promising-but-deferred ideas. |

## The three scripts

### `scripts/ar_run.sh [command...]`
Runs the benchmark (default `./autoresearch.sh`). Times it, captures full output to
a temp file, prints the tail, parses `METRIC` lines, and — if `autoresearch.checks.sh`
exists and the benchmark passed — runs checks (their time does NOT count toward the
metric). Exit code is 0 only if benchmark passed and checks (if any) passed.

### `scripts/ar_log.py`
Two modes:

- **Init** (once per session, or again when the target changes):
  ```
  ar_log.py --init --name "<session name>" --metric-name <primary> --unit <ms|kb|s|...> --direction <lower|higher>
  ```
  Writes a config header to the JSONL, starting a new segment.

- **Log a run** (after every `ar_run.sh`):
  ```
  ar_log.py --status keep|discard|crash|checks_failed --metric <value> --desc "<what you tried>" \
            [--metrics '{"sec_a": 1.2}'] [--asi '{"hypothesis":"...","next_action_hint":"...","rollback_reason":"..."}'] \
            [--checks-failed]
  ```
  - `keep` → `git add -A && git commit` (the change becomes a commit; nothing is
    committed if the working tree is clean).
  - `discard` / `crash` / `checks_failed` → reverts working-tree code changes,
    PRESERVING all `autoresearch.*` files. No commit. If the directory isn't a git
    work tree (or a git command fails), it does NOT pretend to succeed — it prints a
    loud warning that the changes are still present, so you can undo them before the
    next run. (Gitignored build artefacts can survive `git clean`; it warns if any do.)
  - `--checks-failed` makes a `keep` impossible (use it to mirror a checks failure
    you saw in `ar_run.sh`).
  - Appends the run to the JSONL and recomputes confidence.

### `scripts/ar_status.py`
Reads the JSONL and prints a dashboard: counts, baseline vs best, % improvement,
confidence, recent-run table. Run it to reorient after a context reset.

## Status semantics (when to use which)

(The keep/discard *judgement* — primary-metric-is-king, secondary monitors — lives in
SKILL.md's "Decision principles". This is just the mechanical effect of each status.)

- **keep** — primary metric improved. `git add -A && git commit` (the change becomes a commit).
- **discard** — primary metric worse or unchanged. Code reverted; no commit.
- **crash** — the benchmark failed to run (build/runtime error). Log `--metric 0`. Code reverted.
- **checks_failed** — benchmark produced a valid metric, but `autoresearch.checks.sh`
  failed. The optimization broke correctness. Code reverted. You cannot `keep` this.

## JSONL format

Config header (one per segment):
```json
{"type":"config","name":"Speed up sort","metricName":"total_ms","metricUnit":"ms","bestDirection":"lower"}
```
Run line:
```json
{"run":2,"commit":"1effc9d","metric":40.3,"metrics":{"alloc_kb":12},"status":"keep","description":"lower factor","timestamp":1700000000000,"asi":{"hypothesis":"..."}}
```
The current segment = all runs after the last config header. Re-initializing
(target changed) appends a new header and starts a fresh baseline; old runs are
kept in the file but excluded from current-segment stats.

## Confidence score (MAD)

After 3+ measured runs (metric > 0) in the current segment:

```
baseline = first measured run's metric
bestKept = best metric among kept runs (must actually beat baseline)
noise_src = kept-run metrics if >= 3 of them, else all measured metrics
MAD       = median(|v - median(noise_src)| for v in noise_src)   # robust noise floor
confidence = |bestKept - baseline| / MAD
```

- `≥ 2.0×` — improvement likely real
- `1.0–2.0×` — above noise but marginal
- `< 1.0×` — within noise; re-run the same experiment to confirm before trusting it

Two deliberate design choices (fixed after adversarial review):

- **The noise floor prefers kept runs** when there are at least 3 of them. Using *all*
  runs lets deliberately-bad exploratory experiments inflate the noise floor and bury a
  genuine win. Kept runs cluster near the good region, giving a truer noise estimate.
  (Falls back to all measured runs when there aren't enough kept ones yet.)
- **A regression never scores confidence.** If the best kept run isn't actually better
  than baseline, the score is `None` — a worse-than-baseline result must never read as
  "likely real".

Returns nothing when there's too little signal (fewer than 3 measured runs, zero
noise, or no genuine improvement). It is **advisory** — it never auto-discards. The
keep/discard decision is always yours. Confidence matters most on noisy signals
(ML training, Lighthouse, flaky benchmarks) where a single lucky run can mislead.

For the cleanest signal on a noisy target, have `autoresearch.sh` run the workload
several times and report the **median** — that stabilizes each data point at the
source, which is more reliable than leaning on the cross-run confidence score alone.

## ASI — what to record per run

`--asi` takes free-form JSON. Record what would help the NEXT iteration or a fresh
agent, not what you already see in the diff. Especially on `discard`/`crash`: the
code is gone after revert, so the only surviving memory is `--desc` + `--asi`.
Conventional keys (mined by the status/resume views): `hypothesis`,
`next_action_hint`, `rollback_reason`. Add anything else useful: error messages,
bottleneck observations, surprising findings, dead ends.

## Backpressure checks (optional)

Create `autoresearch.checks.sh` ONLY when correctness must be guaranteed (the user
said "tests must pass", "types must check", etc.). Example:
```bash
#!/usr/bin/env bash
set -euo pipefail
pnpm test --run --reporter=dot 2>&1 | tail -50
pnpm typecheck 2>&1 | grep -i error || true
```
Keep output minimal — only the last 80 lines are shown on failure. Suppress
success/progress noise so a failure is easy to read.

## Resuming a session

If `autoresearch.jsonl` exists, you can resume from cold:
1. Read `autoresearch.md` (the curated context).
2. Run `scripts/ar_status.py` (or read the JSONL tail) for the run history.
3. Read `autoresearch.ideas.md` if present; prune stale entries.
4. Skim `git log` to see the kept commits.
Then continue the loop. No in-memory state is needed — the files are the truth.

## Working in an existing repo

- Start on a dedicated branch (`git checkout -b autoresearch/<goal>-<date>`) so the
  experiment commits are isolated and easy to review or drop as a unit.
- Single branch, many commits: every `keep` is one commit. There is no split/finalize
  step — `git log` is the deliverable. When done, the branch can be reviewed, rebased,
  squashed, or merged like any other.
- If the project already has a `.gitignore`, the `autoresearch.*` files will show as
  untracked/committed normally; that's fine — they're part of the session record.
