# sapper-lab-pi-seat:v1 -- the pi seat image (docs/design/pi-seat.md section 3).
# Build it with `python -B -m ops.seat.pi.build` (never implicitly during a run, D-015).
# Node 22 (bookworm-slim, linux/arm64 + amd64 index), pinned by digest; checked 2026-11-27: node v22.23.5.
FROM node:22-bookworm-slim@sha256:be979e5523c76fa4d5ca4ebd3099078f220aa47ec39c48ad5b5df9314debd6eb

# python3 (stdlib only) runs the `lab` client and `seat`; pi's grep/find tools need rg and fd, which pi would
# otherwise try to download at run time (PI_OFFLINE=1 skips that download, leaving the tools broken).
RUN apt-get update \
 && apt-get install -y --no-install-recommends python3 ripgrep fd-find \
 && rm -rf /var/lib/apt/lists/* \
 && ln -s /usr/bin/python3 /usr/local/bin/python

# pi 1.5.2 exactly as pinned by the committed lockfile; no install scripts run, nothing is fetched at run time.
WORKDIR /opt/pi
COPY package.json package-lock.json ./
RUN npm ci --ignore-scripts --omit=dev --no-audit --no-fund \
 && npm cache clean --force \
 && rm -rf /root/.npm \
 && ln -s /opt/pi/node_modules/.bin/pi /usr/local/bin/pi \
 && test "$(pi --version)" = "1.5.2"

COPY seat.py /usr/local/bin/seat
COPY launch.py /usr/local/bin/seat-pi
COPY lab-client.sh /usr/local/bin/lab
COPY instructions.md models.json settings.json /opt/pi-seat/
# The seat user owns nothing in the image; its HOME is a private tmpfs and its workspace a volume.
RUN chmod 0755 /usr/local/bin/seat /usr/local/bin/seat-pi /usr/local/bin/lab \
 && chmod -R a+rX,go-w /opt/pi /opt/pi-seat \
 && groupadd --gid 22001 seat \
 && useradd --uid 21001 --gid 22001 --home-dir /home/seat --no-create-home --shell /bin/bash seat \
 && mkdir -p /home/seat /work /app /inputs /package \
 && chown 21001:22001 /home/seat && chmod 0700 /home/seat \
 && find / -xdev -perm /6000 -type f -exec chmod a-s {} + 2>/dev/null || true

ENV NODE_ENV=production \
    PI_OFFLINE=1 \
    PI_TELEMETRY=0 \
    PI_SKIP_VERSION_CHECK=1 \
    HOME=/home/seat \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONPATH=/app

WORKDIR /work
USER 21001:22001
ENTRYPOINT []
CMD ["python3", "-B", "-c", "import time; time.sleep(3600)"]
