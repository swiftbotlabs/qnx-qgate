#!/bin/bash
# Build Eclipse Mosquitto (MQTT broker + clients) from its release tarball for QNX 8.0 x86_64, unmodified, with its own
# Makefiles, plus qgate's scenario glue.
#
#   third_party/mosquitto/build.sh MOSQUITTO_TARBALL OUT_DIR
#
# MOSQUITTO_TARBALL: mosquitto-2.0.23.tar.gz from https://mosquitto.org/files/source/ (checked against its sha256
# below; Mosquitto is EPL-2.0 / EDL-1.0 and is not stored in this repository).
# OUT_DIR gets mosquitto, mosquitto_pub, mosquitto_sub (as released), qrun (qgate's launcher) and mosquitto.conf.
# Needs the QNX SDP 8.0 environment (qnxsdp-env.sh: qcc, ntox86_64-ar) and GNU make.
#
# Mosquitto's config.mk has a QNX branch (UNAME=QNX adds -lsocket). Build flags, no source change:
#   WITH_TLS=no WITH_CJSON=no      no OpenSSL / cJSON for the target (plain MQTT on 127.0.0.1)
#   WITH_STATIC_LIBRARIES=yes WITH_SHARED_LIBRARIES=no CLIENT_STATIC_LDADD=-lsocket
#                                  clients link libmosquitto.a, so each program is one file in the QNX image
#   BROKER_LDADD="-lm -lsocket"    config.mk links the broker with -ldl, which QNX 8.0 does not have (dlopen() is in
#                                  libc); this is config.mk's own list minus -ldl
# Only src/ (broker) and client/ are built: apps/db_dump fails to link on QNX (ntohl without -lsocket) and is not used.
set -euo pipefail
SHA256=dc815cbd9f27db2fa7fcb06390f7ec1d65b5300827f4c1c7402e62ce9cfd5660
VER=2.0.23
tarball=$1 out=$2
here=$(cd "$(dirname "$0")" && pwd)
echo "$SHA256  $tarball" | sha256sum -c --quiet - || { echo "mosquitto tarball checksum mismatch" >&2; exit 1; }
command -v qcc >/dev/null || { echo "qcc not on PATH (source qnxsdp-env.sh)" >&2; exit 1; }
work=$(mktemp -d "${TMPDIR:-/tmp}/qgate-mosquitto.XXXXXX")
trap 'rm -rf "$work"' EXIT
mkdir -p "$out"
tar -xzf "$tarball" -C "$work" --no-same-owner --no-same-permissions
s=$work/mosquitto-$VER
flags=(UNAME=QNX CROSS_COMPILE= "CC=qcc -Vgcc_ntox86_64" AR=ntox86_64-ar WITH_TLS=no WITH_CJSON=no WITH_DOCS=no
       WITH_STATIC_LIBRARIES=yes WITH_SHARED_LIBRARIES=no CLIENT_STATIC_LDADD=-lsocket "BROKER_LDADD=-lm -lsocket")
make -C "$s/lib" "${flags[@]}" -j"${JOBS:-3}" libmosquitto.a >/dev/null
make -C "$s/client" "${flags[@]}" -j"${JOBS:-3}" >/dev/null
make -C "$s/src" "${flags[@]}" -j"${JOBS:-3}" mosquitto >/dev/null
cp "$s/src/mosquitto" "$s/client/mosquitto_pub" "$s/client/mosquitto_sub" "$out/"
qcc -Vgcc_ntox86_64 -O2 -Wall -Wextra -o "$out/qrun" "$here/qrun.c"
cp "$here/mosquitto.conf" "$out/"
ls -l "$out"
