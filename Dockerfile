# qgate's CI in a container. It gates the committed real QNX 8.0 captures; no QNX SDP, QEMU or network needed to run.
#
#   docker build -t qgate . && docker run --rm qgate        # podman: the same commands
#
# Exit 0 = every gate passed. The log (same format as ci/last-run.log, commit hash included) is printed to stdout.
# The image is also a ready qgate for your own traces (traceprinter text, plain/.gz/.xz):
#
#   docker run --rm --user "$(id -u):$(id -g)" -v "$PWD:/w" -w /w qgate \
#     qgate check run.txt.gz -c qgate.toml -b baseline.json --platform qemu --junit qgate.xml --html qgate.html
FROM python:3.11-slim

# git: the log records which commit was tested; file: the publish check refuses binaries by content
RUN apt-get update \
 && apt-get install -y --no-install-recommends git file \
 && rm -rf /var/lib/apt/lists/*

# the qgate command (no dependencies), installed from a copy so the checkout stays clean
COPY pyproject.toml /tmp/src/
COPY qgate/ /tmp/src/qgate/
RUN pip install --no-cache-dir --no-compile /tmp/src && rm -rf /tmp/src

RUN useradd --create-home --uid 10001 qgate \
 && git config --system --add safe.directory /opt/qgate
WORKDIR /opt/qgate
COPY --chown=qgate:qgate . .
# fail the build if QNX SDP output reached the build context (QNX licence: no redistribution of QNX software)
RUN if find . \( -name '*.kev' -o -name '.qnx-image*' -o -name '*.ifs' -o -name traces \) -print | grep -q .; then \
      echo "refusing: QNX SDP output in the build context" >&2; exit 1; fi

USER qgate
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
CMD ["ci/run.sh", "/tmp/qgate-ci.log"]
