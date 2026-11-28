#!/bin/bash
# Fails if anything from a QNX SDP install or a captured trace would be published (QNX licence: no redistribution).
set -u
cd "$(dirname "$0")/.."
bad=0
files=$(git ls-files 2>/dev/null); [ -z "$files" ] && files=$(find . -type f -not -path "./.git/*" -not -path "*/__pycache__/*" | sed "s|^./||")
for f in $files; do
  case "$f" in *.kev|traces/*|.qnx-image/*|demo/rtdemo) echo "BLOCKED: $f"; bad=1; continue;; esac
  if file "$f" | grep -q 'ELF'; then echo "BLOCKED (binary): $f"; bad=1; fi
  if grep -q -E '^ *TRACE_CYCLES_PER_SEC::' "$f" 2>/dev/null && ! grep -q 'synthetic' "$f"; then echo "BLOCKED (real trace text): $f"; bad=1; fi
done
[ $bad -eq 0 ] && echo "publishable: OK ($(echo "$files" | wc -l) files)"
exit $bad
