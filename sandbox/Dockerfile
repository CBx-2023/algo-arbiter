# Hardened minimal solver sandbox image for sapper-lab (WP2).
# Base digest pinned to locally verified Python 3.12.13 (linux/arm64).
FROM python@sha256:4766d8b510c428e595d74b9cc5bbb2fae8e26316fffb4adc89908d79aacd58a2

# Strip all setuid/setgid bits to harden against privilege escalation.
RUN find / -xdev -perm /6000 -type f -exec chmod a-s {} + 2>/dev/null || true

# Create unprivileged solver account (fixed UID/GID 10001) and fixed mountpoints.
RUN groupadd --gid 10001 solver \
    && useradd --uid 10001 --gid 10001 --home-dir /work --no-create-home --shell /usr/sbin/nologin solver \
    && mkdir -p /input /output /work /solver /tmp \
    && chown root:root /input /solver \
    && chmod 0555 /input /solver \
    && chown 10001:10001 /output /work \
    && chmod 0755 /output /work \
    && chmod 1777 /tmp

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOME=/work \
    TMPDIR=/tmp

WORKDIR /work
USER 10001:10001
ENTRYPOINT []
