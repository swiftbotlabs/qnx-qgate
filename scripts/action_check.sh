#!/bin/bash
# Runs one `qgate check` for action.yml. Inputs come in as environment variables (never spliced into the script).
# Writes junit.xml + report.html under $RUNNER_TEMP, a short job summary, and exits with qgate's own exit code.
set -uo pipefail
out=${RUNNER_TEMP:-/tmp}/qgate
mkdir -p "$out"
args=(check "$QG_TRACE" -c "$QG_CONFIG" --platform "${QG_PLATFORM:-qemu}" --junit "$out/junit.xml" --html "$out/report.html")
[ -n "${QG_BASELINE:-}" ] && args+=(-b "$QG_BASELINE")
qgate "${args[@]}" 2>&1 | tee "$out/qgate.txt"
rc=${PIPESTATUS[0]}
if [ -n "${GITHUB_OUTPUT:-}" ]; then
  echo "junit=$out/junit.xml" >> "$GITHUB_OUTPUT"
  echo "html=$out/report.html" >> "$GITHUB_OUTPUT"
fi
if [ -n "${GITHUB_STEP_SUMMARY:-}" ]; then
  { if [ "$rc" -eq 0 ]; then echo "### qgate: PASS"; else echo "### qgate: FAIL (exit $rc)"; fi
    echo; echo "Trace: \`$QG_TRACE\`"; echo; echo '```'; head -40 "$out/qgate.txt"; echo '```'; } >> "$GITHUB_STEP_SUMMARY"
fi
exit "$rc"
