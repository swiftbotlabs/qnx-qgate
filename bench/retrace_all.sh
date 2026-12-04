#!/bin/bash
# Re-trace every scenario in bench/scenarios/ on QNX 8.0 under QEMU: one boot per scenario file.
#
#   bench/retrace_all.sh OUT_DIR BIN_DIR PI_GOOD_DIR PI_BAD_DIR [scenario-name ...]
#
# BIN_DIR holds qfaults, rtdemo and cyclictest built for QNX x86_64; PI_GOOD_DIR/pi_stress and PI_BAD_DIR/pi_stress
# are rt-tests pi_stress without and with third_party/rt-tests/pi_stress-no-pi.patch (third_party/rt-tests/build.sh
# builds all of them). Then: python3 bench/verdicts.py OUT_DIR > bench/retrace-results.json
# Needs the QNX SDP 8.0 environment (qnxsdp-env.sh) and qemu-system-x86_64.
set -uo pipefail
here=$(cd "$(dirname "$0")/.." && pwd)
out=$1 bin=$2 pig=$3 pib=$4; shift 4
names=${*:-cyclictest deadlock irq pulse pistress-good pistress-bad rtdemo lockorder}
mkdir -p "$out"
for n in $names; do
  b=$bin; extra=()
  case $n in
    pistress-good) b=$pig ;;
    pistress-bad) b=$pib ;;
    cyclictest) extra=(--icount shift=0,sleep=off,align=off --settle 20) ;;
  esac
  t=$(date +%s)
  python3 -u "$here/scripts/retrace.py" "$here/bench/scenarios/$n.txt" --bin "$b" --out "$out/$n" "${extra[@]}" \
    > "$out/$n.log" 2>&1
  rc=$?
  echo "$(date -u +%FT%TZ) $n rc=$rc $(( $(date +%s) - t ))s traces=$(ls "$out/$n"/*.txt 2>/dev/null | wc -l)"
done
