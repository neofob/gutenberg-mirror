# syntax=docker/dockerfile:1
FROM debian:trixie-slim

LABEL org.opencontainers.image.title="Project Gutenberg mirror" \
      org.opencontainers.image.description="Daily rsync mirror of the Project Gutenberg archive via cron" \
      org.opencontainers.image.licenses="AGPL-3.0"

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=UTC \
    GUTENBERG_DEST=/mnt/data/gutenberg

# python3 runs mirror-gutenberg.py, rsync is its only external command,
# cronie (crond) schedules it daily, ca-certificates covers HTTPS
# catalog fetches, and tini is the PID 1 init wrapper (signal forwarding
# and zombie reaping). The crond daemon itself runs as root (it needs
# /run/crond.pid); only the mirror job runs as the unprivileged
# `gutenberg` user (uid:gid 1000:1000).
RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        ca-certificates \
        cronie \
        python3 \
        rsync \
        tini \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 1000 gutenberg \
    && useradd --uid 1000 --gid 1000 --create-home --shell /usr/sbin/nologin gutenberg \
    && mkdir -p /mnt/data/gutenberg \
    && touch /var/log/gutenberg-mirror.log \
    && chown 1000:1000 /mnt/data/gutenberg /var/log/gutenberg-mirror.log

COPY mirror-gutenberg.py /usr/local/bin/
RUN chmod 755 /usr/local/bin/mirror-gutenberg.py

# Baked-in schedule (see crontab). cron.d files must not be
# group/other-writable, hence the explicit 0644.
COPY crontab /etc/cron.d/gutenberg
RUN chmod 0644 /etc/cron.d/gutenberg

# Entrypoint: ensure the destination and log file exist and are owned
# by the mirror user (guards a first-run bind mount auto-created
# root-owned by the Docker daemon). With arguments, run the mirror once
# as that user and exit; otherwise exec crond in the foreground. Only
# the two paths are chowned (never recursively), so a large mirror
# pays no cost. -x load logs job-file load events to stderr (the
# container log).
RUN printf '%s\n' \
        '#!/bin/sh' \
        'mkdir -p /mnt/data/gutenberg /var/log' \
        'touch /var/log/gutenberg-mirror.log' \
        'chown 1000:1000 /mnt/data/gutenberg /var/log/gutenberg-mirror.log' \
        'if [ "$#" -gt 0 ]; then' \
        '    exec runuser -u gutenberg -- /usr/local/bin/mirror-gutenberg.py "$@"' \
        'fi' \
        'exec /usr/sbin/crond -n -x load' \
    > /usr/local/bin/cronie-init \
    && chmod 755 /usr/local/bin/cronie-init

ENTRYPOINT ["/usr/bin/tini", "-v", "--", "/usr/local/bin/cronie-init"]
