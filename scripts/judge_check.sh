#!/bin/sh
# One command, no QNX SDP, no board, no dependencies beyond Python 3.11+:
# runs qgate on 10 real QNX 8.0 kernel traces committed in tests/real/ (5 broken builds, 5 fixed ones)
# and checks that each exits the way it should (1 = the gate fails the build, 0 = it passes).
# Usage, from the repository root:  sh scripts/judge_check.sh
cd "$(dirname "$0")/.." || exit 2
PY=${PYTHON:-python3}
"$PY" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' || { echo "needs Python 3.11+"; exit 2; }
ok=0; bad=0
run() {  # expected-exit  label  trace  config  [baseline]
  want=$1; label=$2; trace=$3; conf=$4; base=$5
  echo "== $label   (expect exit $want)"
  if [ -n "$base" ]; then
    "$PY" -m qgate.cli check "$trace" -c "$conf" -b "$base" --platform qemu ${QGATE_OPTS:-} | grep -E '^(PASS|FAIL|ERROR)'
  else
    "$PY" -m qgate.cli check "$trace" -c "$conf" --platform qemu ${QGATE_OPTS:-} | grep -E '^(PASS|FAIL|ERROR)'
  fi
  # exit status of qgate itself, not of grep
  if [ -n "$base" ]; then "$PY" -m qgate.cli check "$trace" -c "$conf" -b "$base" --platform qemu >/dev/null 2>&1
  else "$PY" -m qgate.cli check "$trace" -c "$conf" --platform qemu >/dev/null 2>&1; fi
  got=$?
  if [ "$got" = "$want" ]; then echo "   exit $got: as expected"; ok=$((ok+1)); else echo "   exit $got: EXPECTED $want"; bad=$((bad+1)); fi
}
B=examples/rtdemo-baseline.json
run 1 "rtdemo, mutex without priority inheritance"       tests/real/tcg/nopi.txt.gz               examples/rtdemo.toml   $B
run 0 "rtdemo, fixed (priority inheritance on)"          tests/real/tcg/good-1.txt.gz             examples/rtdemo.toml   $B
run 1 "rtdemo, same bug hidden behind a MsgSend server"  tests/real/tcg/via-server-nopi.txt.gz    examples/rtdemo.toml   $B
run 0 "rtdemo, behind the server, fixed"                 tests/real/tcg/via-server.txt.gz         examples/rtdemo.toml   $B
run 1 "rt-tests pi_stress, PI removed (it still exits 0)" tests/real/thirdparty/pistress-bad-01.txt.gz  examples/pi_stress.toml
run 0 "rt-tests pi_stress, unmodified"                   tests/real/thirdparty/pistress-good-01.txt.gz examples/pi_stress.toml
run 1 "six processes in a Send/Reply ring"               tests/real/faults/deadlock-broken-09.txt.gz examples/deadlock.toml
run 0 "same ring, last hop by MsgSendPulse()"            tests/real/faults/deadlock-fixed-09.txt.gz  examples/deadlock.toml
run 1 "message queue: writer below a CPU load"           tests/real/faults/mqueue-broken-02.txt.gz   examples/mqueue.toml
run 0 "message queue: writer at the reader's priority"   tests/real/faults/mqueue-fixed-04.txt.gz    examples/mqueue.toml
echo
if [ "$bad" = 0 ]; then echo "ALL $ok MATCH: every broken build fails the gate, every fixed one passes"; exit 0
else echo "$bad OF $((ok+bad)) DID NOT MATCH"; exit 1; fi
