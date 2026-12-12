# Eclipse Mosquitto on QNX 8.0: a real open-source project under qgate

[Eclipse Mosquitto](https://mosquitto.org/) is the widely used open-source MQTT broker, with the `mosquitto_pub` and
`mosquitto_sub` clients (EPL-2.0 / EDL-1.0). Its own build files carry QNX support (`config.mk` adds `-lsocket` when
`UNAME=QNX`; `src/net.c` and `lib/net_mosq.c` have `__QNX__` branches; its changelog lists QNX build fixes).
qgate is run on it **as released**: release 2.0.23 from https://mosquitto.org/files/source/, sha256
`dc815cbd9f27db2fa7fcb06390f7ec1d65b5300827f4c1c7402e62ce9cfd5660`, built with Mosquitto's own Makefiles and the
SDP's `qcc`, no source change. Nothing from Mosquitto is stored here.

| file | what it is | licence |
|---|---|---|
| `build.sh` | checks the tarball's sha256, builds broker + clients with Mosquitto's Makefiles (build flags listed in the script) | Apache-2.0 (qgate) |
| `cbswap.c` | threaded MQTT client for the upstream before/after scenario: one source, linked against libmosquitto 2.0.20 and 2.0.21 (`build.sh`) | Apache-2.0 (qgate) |
| `qrun.c` | scenario launcher: starts a program at a given priority after a delay, stops it after a time limit (the broker never exits by itself) | Apache-2.0 (qgate) |
| `mosquitto.conf` | broker config: listener on 127.0.0.1:1883, anonymous, drops root to the image's user `qnxuser` | Apache-2.0 (qgate) |
| `iosock-prio40/` | mkqnximage snippets for the third layout: restart io-sock with its tunable `qnx.priority="40"` | Apache-2.0 (qgate) |

Build flags only (all in `build.sh`): `UNAME=QNX`, no TLS and no cJSON (plain MQTT on loopback), clients linked
statically against `libmosquitto.a`, and the broker linked without `-ldl` (Mosquitto's `config.mk` adds `-ldl`; QNX 8.0
has `dlopen()` in libc and no libdl). `apps/db_dump` is not built (it fails to link on QNX: `ntohl` without `-lsocket`).

`build.sh` reproduces the binaries the 30 bench runs used: after `ntox86_64-strip`, `mosquitto`, `mosquitto_pub` and
`mosquitto_sub` differ only in their 16-byte GNU build ID (random per link), and `qrun` is identical.

## Reproduce

```sh
. ~/qnx800/qnxsdp-env.sh
third_party/mosquitto/build.sh mosquitto-2.0.23.tar.gz /tmp/mq
grep -v '^below' bench/scenarios/mosquitto.txt > /tmp/above.txt          # one layout per QEMU session
mkdir -p /tmp/img && (cd /tmp/img && mkqnximage --type=qemu --arch=x86_64 --noprompt --ssh-ident=none --cpu=1 \
  --ram=512M --graphics=no --python=no --perl=no --data-size=400)        # 13-s traces need room in /tmp
scripts/retrace.py /tmp/above.txt --bin /tmp/mq --out /tmp/mq-tcg --image /tmp/img
python3 bench/mosquitto_count.py --run /tmp/mq-tcg:qemu                  # gate + raw-event cross-check
```

Third layout (io-sock at priority 40): copy `iosock-prio40/*.custom` into `<image>/local/snippets/` of a separate
image directory (same mkqnximage options) and pass it with `--image`. The serial log then shows
`io-sock qnx.priority: 40`. Under `-icount` add `--icount shift=0,sleep=off,align=off --settle 30`.

Upstream before/after (libmosquitto 2.0.20 vs 2.0.21, [`../../bench/RESULTS.md`](../../bench/RESULTS.md#eclipse-mosquitto-an-upstream-bug-before-and-after-its-fix-release)):

```sh
for v in 2.0.23 2.0.21 2.0.20; do third_party/mosquitto/build.sh mosquitto-$v.tar.gz /tmp/mq; done   # same OUT_DIR
scripts/retrace.py bench/scenarios/mosquitto-upstream.txt --bin /tmp/mq --out /tmp/mq-up --image /tmp/img
python3 bench/upstream_count.py /tmp/mq-up                              # exit 0: 2.0.20 fails 10/10, 2.0.21 passes 10/10
```

What qgate reports on it is in [`../../bench/RESULTS.md`](../../bench/RESULTS.md#eclipse-mosquitto-on-qnx-80).
