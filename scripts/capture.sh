#!/bin/bash
# Build rtdemo with the QNX SDP, put it in a mkqnximage QEMU x86_64 image, boot it (TCG, no KVM needed),
# record a wide-mode kernel trace while it runs, copy the trace back over the serial console, print it.
#
#   scripts/capture.sh NAME [rtdemo args...]      -> traces/NAME.kev, traces/NAME.txt
#
#   QGATE_ICOUNT=shift=0,sleep=off,align=off QGATE_SETTLE=20 scripts/capture.sh ...
#       runs QEMU with -icount (guest clock follows the instruction count, not the host) and waits 20 host
#       seconds after login so boot-time services are idle before the trace starts
#
# Needs: QNX SDP 8.0 sourced (qnxsdp-env.sh) with your own licence, mkqnximage, qemu-system-x86_64.
# Nothing from the SDP is stored in this repository.
set -euo pipefail
name=$1; shift || true
here=$(cd "$(dirname "$0")/.." && pwd)
img=${QGATE_IMAGE_DIR:-$here/.qnx-image}
out=${QGATE_TRACE_DIR:-$here/traces}
mkdir -p "$img" "$out"
qcc -Vgcc_ntox86_64 -O2 -Wall -o "$here/demo/rtdemo" "$here/demo/rtdemo.c"
if [ ! -f "$img/local/options" ]; then
  (cd "$img" && mkqnximage --type=qemu --arch=x86_64 --noprompt --ssh-ident=none --cpu=1 --ram=512M \
     --graphics=no --python=no --perl=no >/dev/null)
  echo "[uid=0 gid=0 perms=0755] opt/rtdemo=$here/demo/rtdemo" >> "$img/local/snippets/data_files.custom"
fi
(cd "$img" && mkqnximage --build >/dev/null)
python3 -u "$here/scripts/qnx_serial.py" "$img" --quiet --timeout 400 ${QGATE_ICOUNT:+--icount "$QGATE_ICOUNT"} --settle "${QGATE_SETTLE:-0}" \
  --cmd "waitfor /data/opt/rtdemo 60" --cmd "sleep 8" \
  --cmd "tracelogger -w -s 3 -f /tmp/$name.kev >/tmp/tl.out 2>&1 & sleep 1; /data/opt/rtdemo --seconds 2 $* >/tmp/$name.out; wait" \
  --fetch "/tmp/$name.kev" "$out/$name.kev" --fetch "/tmp/$name.out" "$out/$name.out"
traceprinter -f "$out/$name.kev" -o "$out/$name.txt"
cat "$out/$name.out"
echo "trace: $out/$name.txt"
