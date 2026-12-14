#!/bin/bash
# qgate's CI, run locally with one command:   ci/run.sh [LOG]      (default LOG: ci/last-run.log)
#
# This script is the CI (GitHub Actions runs it on every push: .github/workflows/ci.yml). It needs only
# Python 3.11+, gzip, git and `file`. No QNX SDP needed: it gates the committed real QNX 8.0 captures.
# Every gate is listed in the log with its exit code; the run fails if any gate fails or checks nothing.
set -uo pipefail
cd "$(dirname "$0")/.."
log=${1:-ci/last-run.log}
tmp=$(mktemp -d "${TMPDIR:-/tmp}/qgate-ci.XXXXXX")
trap 'rm -rf "$tmp"' EXIT
fails=0 gates=0
commit=$(git rev-parse --short HEAD 2>/dev/null || echo none)
dirty=$(git status --porcelain --untracked-files=no 2>/dev/null | grep -v ' ci/last-run.log$' | wc -l)
{
  echo "qgate local CI"
  echo "date:    $(date -u +%FT%TZ)"
  echo "commit:  $commit$([ "$dirty" -gt 0 ] && echo " (+$dirty uncommitted changes)")"
  echo "host:    $(uname -sm), $(python3 --version 2>&1)"
  echo "reproduce: git checkout <commit>; ci/run.sh   (GitHub Actions runs the same script on every push)"
  echo
} > "$log"

gate() {  # gate NAME EXPECTED_RC CMD...   (EXPECTED_RC: 0, or 1 for a gate that must fail the build)
  local name=$1 want=$2; shift 2
  local t0 rc
  t0=$(date +%s.%N)
  "$@" > "$tmp/out" 2>&1
  rc=$?
  gates=$((gates + 1))
  local verdict=PASS
  [ "$rc" -eq "$want" ] || { verdict=FAIL; fails=$((fails + 1)); }
  printf '%-4s %-62s rc=%s want=%s %5.1fs\n' "$verdict" "$name" "$rc" "$want" \
    "$(awk -v a="$t0" -v b="$(date +%s.%N)" 'BEGIN{print b-a}')" >> "$log"
  grep -E '^(Ran |OK|FAILED|FAIL |PASS |ERROR|INFO |publishable|BLOCKED|\| |mutation|SyntaxError|ALL |[0-9]+ OF )' "$tmp/out" | sed 's/^/       /' | head -12 \
    | python3 -c 'import sys; from qgate.cli import redact_times; sys.stdout.write("".join(map(redact_times, sys.stdin)))' \
    >> "$log"   # the log is published: verdicts, chains and counts, no measured times (QNX licence 4.6(i))
}

# 1. unit + real-capture tests (fail if zero tests ran)
tests_run() {
  python3 -m unittest discover -s tests 2>&1 | tee "$tmp/ut"
  grep -qE '^Ran [1-9][0-9]* tests' "$tmp/ut" && tail -1 "$tmp/ut" | grep -q '^OK'
}
gate "unit + real-capture tests (python -m unittest)" 0 tests_run

# 2. the README's two-minute check on real captures: broken build fails, good build passes
gate "README check: rtdemo --no-pi capture fails the gate" 1 \
  python3 -m qgate.cli check tests/real/tcg/nopi.txt.gz -c examples/rtdemo.toml -b examples/rtdemo-baseline.json --platform qemu
gate "README check: rtdemo good capture passes the gate" 0 \
  python3 -m qgate.cli check tests/real/tcg/good-1.txt.gz -c examples/rtdemo.toml -b examples/rtdemo-baseline.json --platform qemu

gate "judge one-command check: 8 real captures, 4 broken fail + 4 fixed pass" 0 sh scripts/judge_check.sh
judge_check_mutant() {  # positive control: with the chain check blind to REPLY edges, the one-command check must say so
  rm -rf "$tmp/j" && mkdir "$tmp/j" && cp -r qgate scripts tests examples "$tmp/j/"
  python3 - "$tmp/j/qgate/analyze.py" <<'PY' || return 3
import sys
p = sys.argv[1]; s = open(p).read()
old = "                nxt = served_by.get(node)"
if old not in s: sys.exit("mutation target not found")
open(p, "w").write(s.replace(old, "                nxt = None", 1))
PY
  sh "$tmp/j/scripts/judge_check.sh"
}
gate "positive control: chain ignores REPLY edges -> judge one-command check fails" 1 judge_check_mutant

# 3. every committed capture of the new checks and of third-party code, through the CLI, against its manifest
while read -r f cfg plat want; do
  case "$f" in ''|\#*) continue;; esac
  gate "capture $(basename "$f" .txt.gz) ($cfg)" "$want" python3 -m qgate.cli check "$f" -c "$cfg" --platform "$plat"
done < tests/real/MANIFEST

# 4. positive controls: break each check in a copy of the code; its tests must then FAIL
mutate() {  # mutate PYFILE OLD NEW TESTMODULE
  rm -rf "$tmp/m" && mkdir "$tmp/m" && cp -r qgate tests examples scripts demo "$tmp/m/"
  python3 - "$tmp/m/$1" "$2" "$3" <<'PY' || return 3
import sys
p, old, new = sys.argv[1:]
s = open(p).read()
if old not in s:
    sys.exit("mutation target not found")
open(p, "w").write(s.replace(old, new, 1))
import py_compile
py_compile.compile(p, doraise=True)   # a mutant that does not even compile would "fail" for the wrong reason
PY
  (cd "$tmp/m" && python3 -m unittest "$4")
}
gate "positive control: model edits applied when their text is not unique -> tests fail" 1 \
  mutate qgate/explain.py "        if n != 1:" "        if n < 1:" tests.test_fixloop
gate "positive control: wait-for graph drops mutex owners -> tests fail" 1 \
  mutate qgate/explain.py "                        owner = w & 0xFFFF" "                        owner = None" tests.test_fixloop
gate "positive control: deadlock fixpoint disabled -> tests fail" 1 \
  mutate qgate/analyze.py "        return frozenset(cand)" "        return frozenset()" tests.test_causal
gate "positive control: missed-interrupt count disabled -> tests fail" 1 \
  mutate qgate/analyze.py "                    missed += 1" "                    absent += 1" tests.test_causal
gate "positive control: pulse depth never grows -> tests fail" 1 \
  mutate qgate/analyze.py "            depth += 1" "            depth += 0" tests.test_causal
gate "positive control: chain check ignores REPLY edges -> tests fail" 1 \
  mutate qgate/analyze.py "                nxt = served_by.get(node)" "                nxt = None" tests.test_chain
gate "positive control: inversion check sees no intruders -> tests fail" 1 \
  mutate qgate/analyze.py "        inv = blocked and any(r in intruders for r in running.values())" "        inv = False" tests.test_real
gate "positive control: absent victim passes again -> tests fail" 1 \
  mutate qgate/analyze.py '        raise KeyError(f"victim thread {victim.label!r} not in trace")   # fail closed: an absent victim is no pass' "        pass" tests.test_causal
gate "positive control: server waiting in MsgReceive counted as stuck -> real hackbench capture fails" 1 \
  mutate qgate/analyze.py "                if not succ(pt) <= cand:" \
  '                if not succ(pt) <= cand | {q for q, s in state.items() if s == "RECEIVE"}:' \
  tests.test_real_causal.UnmodifiedWorkload
gate "positive control: chain check ignores message-queue edges -> real mqueue capture fails" 1 \
  mutate qgate/analyze.py '            elif st[0] in ("MQ_RECEIVE", "MQ_SEND"):' '            elif False:' \
  tests.test_real_causal.MessageQueueInversion
gate "positive control: intruder below the chain end counted -> tests fail" 1 \
  mutate qgate/analyze.py "if r not in path and endp <= prio.get(r, vprio) < vprio" "if r not in path and prio.get(r, vprio) < vprio" \
  tests.test_mqueue
gate "positive control: mqueue check that saw no queue wait passes -> tests fail" 1 \
  mutate qgate/gate.py 'enough_mq = d.get("mq_waits", 0) >= int(spec.get("min_mq_waits", 0))' 'enough_mq = True' \
  tests.test_mqueue
gate "positive control: deadlock check that examined nothing passes -> tests fail" 1 \
  mutate qgate/gate.py 'c.value = d["total_us"] if examined else None' 'c.value = d["total_us"]' tests.test_causal
gate "positive control: deadlock check ignores mutex owners -> tests fail" 1 \
  mutate qgate/analyze.py "            return {ow} if ow and use_mutex and ow in threads_of.get(ow[0], ()) else set()" \
  "            return set()" tests.test_real_causal.MutexLockOrder
gate "positive control: deadlock check ignores mutex owners -> real Mosquitto 2.0.20 ring not found" 1 \
  mutate qgate/analyze.py "            return {ow} if ow and use_mutex and ow in threads_of.get(ow[0], ()) else set()" \
  "            return set()" tests.test_mosquitto_upstream.Before
gate "positive control: an old lock call names the owner of a later wait -> tests fail" 1 \
  mutate qgate/analyze.py "                    mutex_wait.pop(pt, None)   # any other call" "                    pass   # any other call" \
  tests.test_causal
gate "positive control: kernel-refused unlocks count as owner-word mismatches -> real ptsematest test fails" 1 \
  mutate qgate/analyze.py "        if i in refused:" "        if False:" tests.test_clean_workloads
gate "positive control: a dead thread's teardown counted as a wake-up -> tests fail" 1 \
  mutate qgate/analyze.py "        if dead:" "        if False:" tests.test_clean_workloads
gate "positive control: a MsgSend not bound to the server thread it woke -> tests fail" 1 \
  mutate qgate/analyze.py "                served_by[pending_send[0]] = pt" "                pass" tests.test_server_edges
gate "positive control: a deferred reply keeps the old server thread in the chain -> tests fail" 1 \
  mutate qgate/analyze.py "                    del served_by[cl]" "                    pass" tests.test_server_edges
gate "positive control: chain check that followed too few waits passes -> tests fail" 1 \
  mutate qgate/gate.py 'c.value = d["total_us"] if enough_mq and enough else None' 'c.value = d["total_us"] if enough_mq else None' \
  tests.test_server_edges
gate "positive control: two processes of one program, first one taken -> real Mosquitto test fails" 1 \
  mutate qgate/analyze.py "            pids = [p for p in pids if seen.get(p) and max(seen[p], key=seen[p].get) == self.prio]" "            pids = pids[:1]" \
  tests.test_mosquitto.AboveIoSock
gate "positive control: dup2() copies read as own channels -> real Mosquitto capture deadlocks" 1 \
  mutate qgate/analyze.py '                        if _hexint(e.params.get("flags", "0")) & _NTO_COF_DUP2:' '                        if False:' \
  tests.test_mosquitto.BelowIoSock

# 5. the re-trace table in the README is the one bench/verdicts.py wrote
table_matches() {
  python3 - <<'PY'
import json, sys
r = json.load(open("bench/retrace-results.json"))
if not r["runs"] or r["problems"]:
    sys.exit(f"results: {len(r['runs'])} runs, problems: {r['problems']}")
md = open("bench/RESULTS.md").read()
readme = open("README.md").read()
table = md.split("\n\n", 1)[0]          # the re-trace table opens the file; later sections have tables of their own
rows = [l for l in table.splitlines() if l.startswith("| ") and "broken builds caught" not in l]
for s in r["summary"]:
    cell = f"**{s['broken_caught']}/{s['broken_runs']}** | **{s['fixed_flagged']}/{s['fixed_runs']}**"
    if not any(cell in l and s["bug"] in l for l in rows):
        sys.exit(f"RESULTS.md does not match results for {s['set']}")
    if s["broken_caught"] != s["broken_runs"] or s["fixed_flagged"] != 0:
        sys.exit(f"{s['set']}: {s['broken_caught']}/{s['broken_runs']} caught, {s['fixed_flagged']} false alarms")
for l in rows:
    if l not in readme:
        sys.exit("README table differs from bench/RESULTS.md: " + l[:60])
print(f"| {len(r['runs'])} re-traced runs, {len(r['summary'])} bug classes, table matches README")
PY
}
gate "re-trace results: every broken build caught, no false alarm, README table = bench/RESULTS.md" 0 table_matches

# 6. nothing from the QNX SDP, no binaries, no secrets in the tree
gate "publishable (no SDP files, binaries or secrets)" 0 scripts/check_publishable.sh

# 7. the container build: same publish rules, and the check refuses to run where `file` is missing (python:*-slim)
no_file_refused() {  # returns 1 only when check_publishable refuses to run without `file`
  mkdir -p "$tmp/nofile"
  for t in bash sh env git zcat gzip stat grep head sed find wc cat dirname; do
    p=$(command -v "$t") && ln -sf "$p" "$tmp/nofile/$t"
  done
  PATH="$tmp/nofile" scripts/check_publishable.sh > "$tmp/nf" 2>&1
  cat "$tmp/nf"
  grep -q "'file' not installed" "$tmp/nf" && return 1
  return 0
}
gate "positive control: publish check without \`file\` refuses to run" 1 no_file_refused
dockerignore_covers() {  # every QNX SDP output kept out of git is kept out of the image too
  python3 - <<'PY2'
import sys
gi = [l.strip().rstrip("/") for l in open(".gitignore") if l.strip() and not l.startswith("#")]
sdp = [p for p in gi if p in (".qnx-image*", "traces", "demo/rtdemo", "*.kev")]
di = [l.strip() for l in open(".dockerignore") if l.strip() and not l.startswith("#")]
miss = [p for p in sdp if p not in di and "**/" + p not in di]
if len(sdp) != 4 or miss:
    sys.exit(f"SDP patterns in .gitignore: {sdp}; missing from .dockerignore: {miss}")
if "find . \\( -name '*.kev' -o -name '.qnx-image*'" not in open("Dockerfile").read():
    sys.exit("Dockerfile lost its build-context guard")
print(f"| .dockerignore covers {len(sdp)} SDP output patterns; Dockerfile guard present")
PY2
}
gate "container: .dockerignore + Dockerfile keep QNX SDP output out of the image" 0 dockerignore_covers

{
  echo
  if [ "$gates" -gt 0 ] && [ "$fails" -eq 0 ]; then echo "RESULT: PASS ($gates gates)"; else echo "RESULT: FAIL ($fails of $gates gates failed)"; fi
} >> "$log"
cat "$log"
[ "$gates" -gt 0 ] && [ "$fails" -eq 0 ]
