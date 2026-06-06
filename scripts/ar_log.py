#!/usr/bin/env python3
"""
ar_log.py — record one autoresearch experiment result.

This is the deterministic heart of the loop. It does the bookkeeping that is
easy to get subtly wrong if done by hand every iteration:

  - appends one line to autoresearch.jsonl (the append-only run log)
  - on `keep`:    git add -A && git commit  (the improvement becomes a commit)
  - on discard/crash/checks_failed: reverts working-tree code changes while
    PRESERVING every autoresearch.* artefact (jsonl/md/sh/ideas/checks)
  - recomputes the MAD-based confidence score and prints it back

Single branch, many commits: kept experiments stack up as commits on whatever
branch you're on. There is no finalize/split step — `git log` is the history.

Usage:
  ar_log.py --status keep|discard|crash|checks_failed \
            --metric <number> \
            --desc "what this experiment tried" \
            [--metrics '{"compile_ms": 12.3, "render_ms": 4.1}'] \
            [--asi '{"hypothesis": "...", "next_action_hint": "...", "rollback_reason": "..."}'] \
            [--dir <working_dir>]            # defaults to cwd

Init a session once before the first run:
  ar_log.py --init --name "Speed up sort" --metric-name total_ms \
            --unit ms --direction lower [--dir <working_dir>]

Notes:
  - The first run() in a segment is the BASELINE — log it with --status keep
    (or discard; either way it anchors the baseline). Subsequent runs compare to it.
  - `--metric 0` is the convention for crashes (no real measurement).
  - Confidence appears after 3+ measured runs in the current segment.
"""

import argparse
import json
import math
import os
import subprocess
import sys
import time

JSONL = "autoresearch.jsonl"


# --------------------------------------------------------------------------
# jsonl read / reconstruct
# --------------------------------------------------------------------------

def jsonl_path(d):
    return os.path.join(d, JSONL)


def read_entries(d):
    p = jsonl_path(d)
    if not os.path.exists(p):
        return []
    out = []
    with open(p, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return out


def reconstruct(entries):
    """Return (config, runs) for the CURRENT segment.

    A new `{"type":"config"}` header starts a new segment (used when the
    optimization target changes). The current segment = everything after the
    last config header (runs before any config also count as segment 0).
    """
    config = {"metricName": "metric", "metricUnit": "", "bestDirection": "lower", "name": None}
    runs = []
    for e in entries:
        if e.get("type") == "config":
            # New segment: reset run list, update config.
            config = {
                "metricName": e.get("metricName", config["metricName"]),
                "metricUnit": e.get("metricUnit", config["metricUnit"]),
                "bestDirection": e.get("bestDirection", config["bestDirection"]),
                "name": e.get("name", config.get("name")),
            }
            runs = []
        elif "run" in e:
            runs.append(e)
    return config, runs


def total_run_count(entries):
    return sum(1 for e in entries if "run" in e)


# --------------------------------------------------------------------------
# confidence (Median Absolute Deviation) — faithful to pi-autoresearch
# --------------------------------------------------------------------------

def median(xs):
    if not xs:
        return 0.0
    s = sorted(xs)
    n = len(s)
    mid = n // 2
    return (s[mid - 1] + s[mid]) / 2 if n % 2 == 0 else s[mid]


def is_better(cur, best, direction):
    return cur < best if direction == "lower" else cur > best


def compute_confidence(runs, direction):
    """How big is the best *genuine improvement* relative to the noise floor?

    confidence = (baseline - best_kept toward better) / MAD, where MAD is the
    Median Absolute Deviation of the measured metric values — a robust noise
    estimate. A score of 2.0x means the win is twice the noise floor.

    Returns None when there's too little signal to judge honestly: fewer than 3
    measured runs, zero measured noise (MAD==0), or — importantly — when the best
    kept run is NOT actually better than baseline (a regression must never read as
    "likely real"). We also prefer the noise floor from runs that landed near the
    best config (kept runs) when there are enough of them, so that wide
    exploratory swings during search don't inflate the noise floor and unfairly
    bury a real win. Falls back to all measured runs when kept runs are too few.
    """
    measured = [r for r in runs if isinstance(r.get("metric"), (int, float)) and r["metric"] > 0]
    if len(measured) < 3:
        return None

    baseline = measured[0]["metric"]  # first measured run anchors the baseline
    best_kept = None
    for r in measured:
        if r.get("status") == "keep":
            if best_kept is None or is_better(r["metric"], best_kept, direction):
                best_kept = r["metric"]
    # No kept run, or the best kept run isn't an actual improvement → no claim.
    if best_kept is None or best_kept == baseline or not is_better(best_kept, baseline, direction):
        return None

    # Noise floor: prefer kept runs (clustered near the good region) if we have
    # at least 3; otherwise use all measured runs. This keeps the floor from
    # being dominated by deliberately-bad exploratory experiments.
    kept_vals = [r["metric"] for r in measured if r.get("status") == "keep"]
    noise_source = kept_vals if len(kept_vals) >= 3 else [r["metric"] for r in measured]
    med = median(noise_source)
    mad = median([abs(v - med) for v in noise_source])
    if mad == 0:
        return None
    return abs(best_kept - baseline) / mad


def confidence_label(conf):
    if conf is None:
        return ""
    if conf >= 2.0:
        return f"conf {conf:.1f}x — improvement likely real"
    if conf >= 1.0:
        return f"conf {conf:.1f}x — above noise but marginal"
    return f"conf {conf:.1f}x — WITHIN NOISE, consider re-running to confirm"


# --------------------------------------------------------------------------
# git: commit on keep, revert-but-preserve on everything else
# --------------------------------------------------------------------------

def git(args, d, timeout=20):
    return subprocess.run(
        ["git", *args], cwd=d, capture_output=True, text=True, timeout=timeout
    )


def in_git_worktree(d):
    r = git(["rev-parse", "--is-inside-work-tree"], d)
    return r.returncode == 0 and r.stdout.strip() == "true"


# Pathspecs that exclude every autoresearch.* artefact from a git operation.
_EXCLUDE_AR = [":(exclude,glob)**/autoresearch.*", ":(exclude,glob)**/autoresearch.*/**"]


def has_code_changes(d):
    """True if there are staged/unstaged/untracked changes to NON-autoresearch files."""
    r = git(["status", "--porcelain", "--", ".", *_EXCLUDE_AR], d)
    return bool(r.stdout.strip())


def git_commit(d, desc, status, metric, metrics, metric_name):
    git(["add", "-A"], d)
    # Only the autoresearch.* bookkeeping changed? Then the experiment was a
    # no-op on real code — don't bury a metric-less commit in code history.
    if not has_code_changes(d) and git(["diff", "--cached", "--quiet"], d).returncode == 0:
        return None, "nothing to commit (working tree clean)"
    if not has_code_changes(d):
        # Staged content is autoresearch.* only — unstage it, report no-op.
        git(["reset", "-q"], d)
        return None, "no code change — only autoresearch.* differed (not committed)"
    trailer = json.dumps({"status": status, (metric_name or "metric"): metric, **metrics})
    msg = f"{desc}\n\nResult: {trailer}"
    r = git(["commit", "-m", msg], d)
    if r.returncode != 0:
        return None, f"git commit failed: {(r.stdout + r.stderr).strip()[:200]}"
    sha = git(["rev-parse", "--short=7", "HEAD"], d).stdout.strip()
    return sha, f"committed {sha}"


def git_revert_preserving(d):
    """Throw away code changes from a failed experiment, but keep autoresearch.*
    so the run log / md / ideas you just wrote survive the revert.

    Reports HONESTLY: if this isn't a git work tree or a git command fails, it
    says so loudly instead of falsely claiming success — a silent non-revert
    would contaminate every subsequent benchmark.
    """
    if not in_git_worktree(d):
        return ("⚠️ NOT a git repo — could NOT revert. The failed experiment's code "
                "changes are STILL in the working tree. Undo them manually before the "
                "next run, or run `git init` and re-baseline.")
    co = git(["checkout", "--", ".", *_EXCLUDE_AR], d)
    # -fd removes untracked dirs/files; excludes keep autoresearch.* safe.
    cl = git(["clean", "-fd", "-e", "autoresearch.*", "-e", "**/autoresearch.*/**"], d)
    if co.returncode != 0 or cl.returncode != 0:
        err = (co.stderr + cl.stderr).strip()[:200]
        return f"⚠️ revert may be INCOMPLETE (git error: {err}). Check `git status` before continuing."
    note = "reverted code changes — autoresearch.* preserved"
    # Gitignored build artefacts survive `git clean` without -x; warn if any linger.
    leftover = git(["status", "--porcelain", "--ignored", "--", ".", *_EXCLUDE_AR], d)
    if any(l.startswith("!!") for l in leftover.stdout.splitlines()):
        note += " (note: gitignored files from this run may persist — clean them if they affect the benchmark)"
    return note


# --------------------------------------------------------------------------
# commands
# --------------------------------------------------------------------------

def cmd_init(a):
    d = a.dir
    header = {
        "type": "config",
        "name": a.name,
        "metricName": a.metric_name,
        "metricUnit": a.unit or "",
        "bestDirection": a.direction or "lower",
    }
    with open(jsonl_path(d), "a", encoding="utf-8") as f:
        f.write(json.dumps(header) + "\n")
    print(f"Initialized: {a.name}")
    print(f"Metric: {a.metric_name} ({a.unit or 'unitless'}, {a.direction or 'lower'} is better)")
    print("Config header written to autoresearch.jsonl. Run the baseline next, then log it.")
    return 0


def cmd_log(a):
    d = a.dir

    # Validate ALL inputs before doing anything with side effects (commit/revert/
    # append). A typo in --metrics/--asi must not leave the tree dirty and the run
    # unrecorded — fail cleanly and let the caller retry.
    try:
        metrics = json.loads(a.metrics) if a.metrics else {}
        if not isinstance(metrics, dict):
            raise ValueError("--metrics must be a JSON object, e.g. '{\"alloc_kb\": 12}'")
    except (json.JSONDecodeError, ValueError) as e:
        print(f"ERROR: invalid --metrics JSON: {e}. Nothing was changed; fix and re-run.", file=sys.stderr)
        return 2
    try:
        asi = json.loads(a.asi) if a.asi else None
        if asi is not None and not isinstance(asi, dict):
            raise ValueError("--asi must be a JSON object, e.g. '{\"hypothesis\": \"...\"}'")
    except (json.JSONDecodeError, ValueError) as e:
        print(f"ERROR: invalid --asi JSON: {e}. Nothing was changed; fix and re-run.", file=sys.stderr)
        return 2

    # Guard: can't keep a result whose correctness checks failed.
    if a.status == "keep" and a.checks_failed:
        print("ERROR: cannot keep — checks failed. Log as checks_failed instead.", file=sys.stderr)
        return 2

    entries = read_entries(d)
    config, runs = reconstruct(entries)
    direction = config["bestDirection"]
    metric_name = config["metricName"]
    unit = config["metricUnit"]

    run_no = total_run_count(entries) + 1
    entry = {
        "run": run_no,
        "commit": "",
        "metric": a.metric,
        "metrics": metrics,
        "status": a.status,
        "description": a.desc,
        "timestamp": int(time.time() * 1000),
    }
    if asi:
        entry["asi"] = asi

    git_note = ""
    if a.status == "keep":
        sha, git_note = git_commit(d, a.desc, a.status, a.metric, metrics, metric_name)
        if sha:
            entry["commit"] = sha
    else:
        git_note = git_revert_preserving(d)

    with open(jsonl_path(d), "a", encoding="utf-8") as f:
        f.write(json.dumps(entry) + "\n")

    # Recompute confidence over the segment that now includes this run.
    _, runs_now = reconstruct(read_entries(d))
    conf = compute_confidence(runs_now, direction)

    # Baseline = first MEASURED run (metric>0), matching ar_status / compute_confidence.
    # Using the first run blindly would treat an initial crash (metric 0) as the baseline.
    measured_now = [r for r in runs_now if isinstance(r.get("metric"), (int, float)) and r["metric"] > 0]
    baseline = measured_now[0]["metric"] if measured_now else None
    print(f"#{run_no} {a.status} — {a.desc}")
    if baseline is not None and a.metric and a.metric > 0 and baseline > 0 and a.metric != baseline:
        pct = (a.metric - baseline) / baseline * 100
        sign = "+" if pct > 0 else ""
        better = is_better(a.metric, baseline, direction)
        print(f"   {metric_name}: {a.metric}{unit}  vs baseline {baseline}{unit}  ({sign}{pct:.1f}%) {'✓ better' if better else '✗ worse'}")
    if metrics:
        print("   secondary: " + "  ".join(f"{k}={v}" for k, v in metrics.items()))
    if git_note:
        print(f"   git: {git_note}")
    lbl = confidence_label(conf)
    if lbl:
        print(f"   {lbl}")
    seg_count = len(runs_now)
    print(f"   ({seg_count} experiments this segment)")
    return 0


def main():
    p = argparse.ArgumentParser(description="autoresearch logger")
    p.add_argument("--dir", default=os.getcwd())
    p.add_argument("--init", action="store_true")
    # init args
    p.add_argument("--name")
    p.add_argument("--metric-name", dest="metric_name")
    p.add_argument("--unit", default="")
    p.add_argument("--direction", default="lower", choices=["lower", "higher"])
    # log args
    p.add_argument("--status", choices=["keep", "discard", "crash", "checks_failed"])
    p.add_argument("--metric", type=float)
    p.add_argument("--desc")
    p.add_argument("--metrics")
    p.add_argument("--asi")
    p.add_argument("--checks-failed", dest="checks_failed", action="store_true",
                   help="set when the last benchmark passed but checks failed; blocks --status keep")
    a = p.parse_args()

    if a.init:
        if not a.name or not a.metric_name:
            p.error("--init requires --name and --metric-name")
        return cmd_init(a)

    if not a.status or a.metric is None or not a.desc:
        p.error("logging a run requires --status, --metric, and --desc")
    return cmd_log(a)


if __name__ == "__main__":
    sys.exit(main())
