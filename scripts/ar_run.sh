#!/usr/bin/env bash
# ar_run.sh — run one experiment: time it, capture output, parse METRIC lines,
# and (if present) run backpressure checks after a passing benchmark.
#
# This mirrors pi-autoresearch's run_experiment: a single command you call every
# iteration so timing, truncation, metric parsing, and correctness checks are
# consistent run-to-run instead of reinvented each time.
#
# Usage:
#   ar_run.sh [command...]
#     With no args, runs ./autoresearch.sh (the convention). With args, runs them.
#
# Behaviour:
#   - Times wall-clock duration.
#   - Captures full output to a temp file; prints the tail (last ~40 lines) so
#     the agent's context stays lean. Full path is printed for drill-down.
#   - Parses `METRIC name=value` lines and echoes a compact summary plus a
#     ready-to-paste suggestion for ar_log.py.
#   - If autoresearch.checks.sh exists AND the benchmark exited 0, runs it.
#     Checks time does NOT count toward the metric. A checks failure is flagged
#     so you log the run as `checks_failed` (which reverts, like a crash).
#
# Exit code: 0 if benchmark passed AND (no checks OR checks passed); non-zero otherwise.
# Always follow ar_run.sh with ar_log.py to record the result.

set -uo pipefail

CMD=("$@")
if [ ${#CMD[@]} -eq 0 ]; then
  if [ -x ./autoresearch.sh ] || [ -f ./autoresearch.sh ]; then
    CMD=(bash ./autoresearch.sh)
  else
    echo "ERROR: no command given and ./autoresearch.sh not found." >&2
    exit 1
  fi
fi

TMP="$(mktemp 2>/dev/null || mktemp -t ar-run)"

# Portable high-resolution wall clock. `date +%N` is unreliable on BSD/macOS
# (emits a literal 'N'), so use python3's time.time() which is always sub-second.
now() { python3 -c 'import time; print(time.time())'; }

start=$(now)
"${CMD[@]}" >"$TMP" 2>&1
bench_code=$?
end=$(now)
dur=$(awk -v a="$start" -v b="$end" 'BEGIN{printf "%.1f", b-a}')

# ---- tail of output (keep context lean) -------------------------------------
TAIL_LINES=40
total_lines=$(wc -l <"$TMP" | tr -d ' ')

echo "── experiment output (tail, $TAIL_LINES of $total_lines lines) ──"
tail -n "$TAIL_LINES" "$TMP"
echo "── end output ──"
echo "full output: $TMP"

# ---- METRIC parsing ---------------------------------------------------------
# Format: METRIC name=value (value must be a finite number). Last wins per name.
metrics_summary="$(
  awk '
    { sub(/\r$/, "") }   # tolerate CRLF output (Windows tools, some loggers)
    /^METRIC[ \t]+[A-Za-z0-9_.µ]+=[^ \t]+[ \t]*$/ {
      split($0, a, /[ \t]+/); split(a[2], kv, "=");
      v = kv[2] + 0;
      # accept optional leading +/-, decimals, and scientific notation
      if (kv[2] ~ /^[-+]?([0-9]+\.?[0-9]*|\.[0-9]+)([eE][-+]?[0-9]+)?$/) m[kv[1]] = v;
    }
    END { for (k in m) printf "%s=%s\n", k, m[k] }
  ' "$TMP"
)"

echo ""
if [ -n "$metrics_summary" ]; then
  echo "📐 parsed metrics:"
  echo "$metrics_summary" | sed 's/^/   /'
else
  echo "⚠️  no METRIC lines found. Your benchmark should print lines like: METRIC total_ms=42.3"
fi

# ---- status -----------------------------------------------------------------
echo ""
if [ "$bench_code" -ne 0 ]; then
  echo "💥 benchmark FAILED (exit $bench_code) in ${dur}s  → log as crash (metric 0)"
  exit "$bench_code"
fi
echo "✅ benchmark PASSED in ${dur}s"

# ---- backpressure checks (optional) -----------------------------------------
if [ -f ./autoresearch.checks.sh ]; then
  CTMP="$(mktemp -t ar-checks-XXXXXX.log)"
  bash ./autoresearch.checks.sh >"$CTMP" 2>&1
  checks_code=$?
  if [ "$checks_code" -ne 0 ]; then
    echo "💥 CHECKS FAILED (exit $checks_code) → log as checks_failed (metric is valid, but correctness broke)"
    echo "── checks output (last 80 lines) ──"
    tail -n 80 "$CTMP"
    echo "── end checks ──"
    exit 1
  fi
  echo "✅ checks passed"
fi

echo ""
echo "next: record this run with scripts/ar_log.py --status keep|discard --metric <value> --desc \"...\" --asi '{\"hypothesis\":\"...\"}'"
exit 0
