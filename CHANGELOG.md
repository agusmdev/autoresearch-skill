# Changelog

## 1.0.0

First public release.

A Claude skill reimplementing the [pi-autoresearch](https://github.com/davebcn87/pi-autoresearch)
autonomous optimization loop (try → measure → keep/revert → repeat) for Claude / Claude Code.

- Single branch, many commits: each kept experiment is one commit; no finalize/split step.
- Bundled scripts: `ar_run.sh` (timing + `METRIC` parsing + optional correctness checks),
  `ar_log.py` (commit-on-keep, revert-on-discard preserving `autoresearch.*`, JSONL log,
  MAD confidence score), `ar_status.py` (dashboard from the log).
- Optional backpressure checks (`autoresearch.checks.sh`) gate `keep` on correctness.
- Confidence scoring distinguishes real gains from benchmark noise (advisory only).
- Hardened via blind adversarial review: honest revert reporting in non-git/failure cases,
  regression-safe confidence, kept-runs noise floor, pre-side-effect JSON validation,
  clean-tree precondition, portable timing/`METRIC` parsing.
