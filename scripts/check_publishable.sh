#!/bin/bash
# Fails if anything from a QNX SDP install would be published (QNX licence: no redistribution of QNX software),
# or a secret-looking file or string slipped in.
# Allowed: traceprinter TEXT of our own demo app's runs, gzip'd, under tests/real/ (test fixtures, unmodified captures).
# Blocked: binary .kev traces, traces/ and image dirs, any ELF binary, trace text outside tests/real/, files > 4 MB,
#          private keys, tokens, licence keys.
set -u
cd "$(dirname "$0")/.."
for t in file zcat stat; do   # fail closed: without `file` the binary check would pass everything
  command -v "$t" >/dev/null || { echo "check_publishable: '$t' not installed"; exit 1; }
done
bad=0
files=$(git ls-files 2>/dev/null); [ -z "$files" ] && files=$(find . -type f -not -path "./.git/*" -not -path "*/__pycache__/*" | sed "s|^./||")
n=0
for f in $files; do
  n=$((n + 1))
  case "$f" in *.kev|traces/*|.qnx-image*/*|demo/rtdemo|demo/rtdemo-*|*.ifs|*.vmdk|*.bin) echo "BLOCKED: $f"; bad=1; continue;; esac
  if [ "$(stat -c %s "$f")" -gt 4194304 ]; then echo "BLOCKED (> 4 MB): $f"; bad=1; continue; fi
  if file -b "$f" | grep -q 'ELF'; then echo "BLOCKED (binary): $f"; bad=1; continue; fi
  if head -c 20 "$f" | grep -q 'TRACE_HEADER_BEGIN'; then echo "BLOCKED (binary .kev trace): $f"; bad=1; continue; fi
  case "$f" in
    tests/real/*.txt.gz)
      if ! zcat "$f" 2>/dev/null | head -1 | grep -q '^TRACEPRINTER version'; then echo "BLOCKED (not traceprinter text): $f"; bad=1; fi
      continue;;
  esac
  if grep -q -E '^ *TRACE_CYCLES_PER_SEC::' "$f" 2>/dev/null && ! grep -q 'synthetic' "$f"; then echo "BLOCKED (real trace text outside tests/real): $f"; bad=1; fi
  if grep -q -I -E -e '-----BEGIN [A-Z ]*PRIVATE KEY-----' -e 'gh[pousr]_[A-Za-z0-9]{30,}' -e 'AKIA[0-9A-Z]{16}' \
       -e 'xox[abp]-[0-9A-Za-z-]{10,}' -e '[0-9]{6}-[0-9]{8}' -e '(MYQNX|myqnx)_(USER|PASS)' "$f" 2>/dev/null; then
    case "$f" in scripts/check_publishable.sh) ;; *) echo "BLOCKED (secret-looking string): $f"; bad=1;; esac
  fi
done
[ "$n" -eq 0 ] && { echo "check_publishable: no files checked"; exit 1; }
[ $bad -eq 0 ] && echo "publishable: OK ($n files)"
exit $bad
