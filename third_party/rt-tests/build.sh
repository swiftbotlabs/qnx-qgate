#!/bin/bash
# Build the third-party programs qgate is validated on, from source, for QNX 8.0 x86_64, plus qgate's own demos.
#
#   third_party/rt-tests/build.sh RT_TESTS_TARBALL OUT_DIR
#
# RT_TESTS_TARBALL: rt-tests-2.11.tar.xz from https://mirrors.edge.kernel.org/pub/linux/utils/rt-tests/
# (checked against its sha256 below; rt-tests is GPL-2.0 and is not stored in this repository).
# OUT_DIR gets bin/{cyclictest,pmqtest,hackbench,ptsematest,sigwaittest,signaltest,rt-migrate-test,qfaults,rtdemo}, pi-good/pi_stress (as released) and pi-bad/pi_stress (with
# pi_stress-no-pi.patch). The rt-tests sources are compiled unmodified except for that patch; the QNX glue is in
# this directory (qnx_compat.h is force-included; include/ shadows <sys/syscall.h> and <numa.h>).
# Needs the QNX SDP 8.0 environment (qnxsdp-env.sh: qcc).
set -euo pipefail
SHA256=c01ce99d4b86a99ef83fb75ddc97ddd7669eb85996a2c35bc9ad9e83ecad47bc
tarball=$1 out=$2
here=$(cd "$(dirname "$0")" && pwd)
root=$(cd "$here/../.." && pwd)
echo "$SHA256  $tarball" | sha256sum -c --quiet - || { echo "rt-tests tarball checksum mismatch" >&2; exit 1; }
work=$(mktemp -d "${TMPDIR:-/tmp}/qgate-rt-tests.XXXXXX")
trap 'rm -rf "$work"' EXIT
mkdir -p "$work/good" "$work/bad" "$out/bin" "$out/pi-good" "$out/pi-bad"
tar -xJf "$tarball" -C "$work/good" --no-same-owner --no-same-permissions
tar -xJf "$tarball" -C "$work/bad" --no-same-owner --no-same-permissions
(cd "$work/bad/rt-tests-2.11" && patch -p1 --quiet < "$here/pi_stress-no-pi.patch")
CC="qcc -Vgcc_ntox86_64 -O2 -D_QNX_SOURCE -DVERSION=2.11 -include $here/qnx_compat.h -I$here/include"
glue="$here/qnx_rtsched.c $here/qnx_compat.c"
for v in good bad; do
  s=$work/$v/rt-tests-2.11/src
  $CC -I"$s/include" -o "$out/pi-$v/pi_stress" "$s/pi_tests/pi_stress.c" "$s/lib/rt-utils.c" "$s/lib/rt-error.c" $glue
done
s=$work/good/rt-tests-2.11/src
$CC -I"$s/include" -I"$s/cyclictest" -o "$out/bin/cyclictest" "$s/cyclictest/cyclictest.c" "$s/lib/rt-utils.c" \
  "$s/lib/rt-error.c" "$s/lib/rt-numa.c" "$s/lib/histogram.c" $glue "$here/qnx_numa.c"
# pmqtest and hackbench: an unmodified workload with no planted bug (bench/scenarios/pmqtest-hackbench.txt)
$CC -I"$s/include" -o "$out/bin/pmqtest" "$s/pmqtest/pmqtest.c" "$s/lib/rt-utils.c" "$s/lib/rt-error.c" $glue \
  "$here/qnx_getcpu.c"
$CC -include strings.h -I"$s/include" -o "$out/bin/hackbench" "$s/hackbench/hackbench.c" $glue -lsocket
# more unmodified workloads, no planted bug (bench/scenarios/clean-workloads.txt). svsematest is not built: QNX 8.0's
# C library declares the SysV semaphore calls (semget/semop/semctl) but no SDP library implements them.
for p in ptsematest sigwaittest; do
  $CC -I"$s/include" -o "$out/bin/$p" "$s/$p/$p.c" "$s/lib/rt-utils.c" "$s/lib/rt-error.c" $glue "$here/qnx_getcpu.c"
done
$CC -I"$s/include" -o "$out/bin/signaltest" "$s/signaltest/signaltest.c" "$s/lib/rt-utils.c" "$s/lib/rt-error.c" \
  "$s/lib/rt-numa.c" $glue "$here/qnx_numa.c"
$CC -I"$s/include" -o "$out/bin/rt-migrate-test" "$s/rt-migrate-test/rt-migrate-test.c" "$s/lib/rt-utils.c" \
  "$s/lib/rt-error.c" $glue "$here/qnx_getcpu.c"
qcc -Vgcc_ntox86_64 -O2 -Wall -o "$out/bin/qfaults" "$root/demo/qfaults.c"
qcc -Vgcc_ntox86_64 -O2 -Wall -o "$out/bin/rtdemo" "$root/demo/rtdemo.c"
ls -l "$out"/bin "$out"/pi-good "$out"/pi-bad
