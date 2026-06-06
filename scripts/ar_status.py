#!/usr/bin/env python3
"""
ar_status.py — print a compact dashboard of the current autoresearch session.

Reads autoresearch.jsonl and summarizes the current segment: run counts,
baseline vs best, % improvement, confidence, and the recent run table. Use it
to reorient after a context reset or to report progress to the user.

Usage: ar_status.py [--dir <working_dir>] [--n <recent_rows>]
"""
import argparse
import json
import os
import sys

# Reuse confidence + reconstruct logic by importing the sibling module.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ar_log import read_entries, reconstruct, compute_confidence, is_better, confidence_label  # noqa: E402


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--dir", default=os.getcwd())
    p.add_argument("--n", type=int, default=10)
    a = p.parse_args()

    entries = read_entries(a.dir)
    if not entries:
        print("No autoresearch session yet (autoresearch.jsonl not found).")
        return 0

    config, runs = reconstruct(entries)
    name = config.get("name") or "Autoresearch"
    metric_name = config["metricName"]
    unit = config["metricUnit"]
    direction = config["bestDirection"]

    kept = [r for r in runs if r.get("status") == "keep"]
    disc = [r for r in runs if r.get("status") == "discard"]
    crash = [r for r in runs if r.get("status") == "crash"]
    cf = [r for r in runs if r.get("status") == "checks_failed"]

    measured = [r for r in runs if isinstance(r.get("metric"), (int, float)) and r["metric"] > 0]
    baseline = measured[0]["metric"] if measured else None
    best = None
    best_run = None
    for r in kept:
        if isinstance(r.get("metric"), (int, float)) and r["metric"] > 0:
            if best is None or is_better(r["metric"], best, direction):
                best = r["metric"]
                best_run = r["run"]

    print(f"🔬 {name}")
    print(f"   metric: {metric_name} ({unit or 'unitless'}, {direction} is better)")
    counts = f"{len(runs)} runs  {len(kept)} kept"
    if disc:
        counts += f"  {len(disc)} discarded"
    if crash:
        counts += f"  {len(crash)} crashed"
    if cf:
        counts += f"  {len(cf)} checks_failed"
    print(f"   {counts}")
    if baseline is not None:
        print(f"   baseline: {baseline}{unit} (#{measured[0]['run']})")
    if best is not None and baseline is not None and baseline != 0:
        pct = (best - baseline) / baseline * 100
        sign = "+" if pct > 0 else ""
        print(f"   best:     {best}{unit} (#{best_run})  ({sign}{pct:.1f}%)")
    conf = compute_confidence(runs, direction)
    lbl = confidence_label(conf)
    if lbl:
        print(f"   {lbl}")

    print()
    print(f"   recent runs (last {min(a.n, len(runs))}):")
    for r in runs[-a.n:]:
        m = r.get("metric")
        delta = ""
        if isinstance(m, (int, float)) and m > 0 and baseline and baseline != 0 and m != baseline:
            p_ = (m - baseline) / baseline * 100
            delta = f" ({'+' if p_ > 0 else ''}{p_:.1f}%)"
        asi = r.get("asi") or {}
        hyp = asi.get("hypothesis") or asi.get("next_action_hint") or ""
        hyp = f"  | {hyp}" if hyp else ""
        print(f"   #{r['run']:<3} {r.get('status',''):<14} {m}{unit}{delta}  {r.get('description','')}{hyp}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
