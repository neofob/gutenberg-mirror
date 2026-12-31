# Docker setup simplification — design

## Intent and why

Follow `neofob/apt-mirror-py3`'s Docker packaging instead of the current
heavier setup. The current `entrypoint.sh` (246 lines) re-implements a
cron-expression matcher and polling loop because the container defaults to
uid 1000, where `crond` cannot run, and it generates a wrapper script plus
a cron entry at container start. The reference instead runs `crond` as
root, runs only the *job* as uid 1000, bakes the cron entry into the
image at build time, and generates a tiny init script in the `Dockerfile`.

## Goals

- Delete `entrypoint.sh`; generate a small `/usr/local/bin/cronie-init`
  in the `Dockerfile` (mirror of the reference's `cronie-init`).
- Bake the schedule into a single `crontab` file copied to
  `/etc/cron.d/gutenberg` at build time (0644).
- Run `crond` as root via `tini`; the mirror job runs as the
  `gutenberg` user (uid:gid 1000:1000).
- `cronie-init` keeps one-off runs working: with arguments it execs
  `mirror-gutenberg.py` with those arguments and exits.
- `docker-compose.yml` reduced to `build: .`, `restart: unless-stopped`,
  and one bind mount; no `user:` or `environment:` block.
- Host path separated from the fixed container path: compose interpolates
  `${GUTENBERG_HOST_DEST:-/mnt/data/gutenberg}` mounted at
  `/mnt/data/gutenberg`. `default_settings.env` holds only that host path.
- Update `README.md` (Docker section) and rewrite `tests/test_docker.py`
  for the new layout. Existing uncommitted changes to `Dockerfile`,
  `docker-compose.yml`, `entrypoint.sh` (already matching parts of this
  design, e.g. `crond -f -n -x load`, `tini -v`) are subsumed by it.

## Non-goals / anti-goals

- No change to `mirror-gutenberg.py` behavior, CLI, or environment
  variables it reads.
- No runtime configurability of the scheduled run: schedule and
  `GUTENBERG_*` settings for cron jobs are fixed at build time (see
  Approaches). No wrapper script, no schedule-matching loop, no
  `MIRROR_*` variables, no `USER` directive, no `VOLUME`.
- Not an anti-goal to keep `GUTENBERG_*` working for one-off runs:
  `docker run ... --dry-run` etc. pass arguments through `cronie-init`
  and the script reads the environment as before.

## Constraints

- `crond` (cronie) must run as root (`/run/crond.pid`, setuid); the job
  runs as `gutenberg`. Cronie chdirs each job into the user's home, so
  the home directory must exist (`--create-home`).
- Cron jobs do not inherit `docker run -e` variables reliably, so
  scheduled-run settings go in the `crontab` file as `VAR=value` lines
  (cron.d syntax, as the reference does for `PATH`), not in the
  `Dockerfile` `ENV` and not in compose `environment:`.
- `cron.d` files must not be group/other-writable: `chmod 0644`.
- The bind-mounted host directory may be auto-created root-owned by the
  Docker daemon, so `cronie-init` `mkdir -p`s and `chown`s only the
  destination and log file (non-recursive) before starting `crond`.

## Approaches considered

1. **Faithful to the reference (chosen).** Baked `crontab`, generated
   `cronie-init`, root `crond`, job as uid 1000, minimal compose.
   Trade-off: changing the schedule or `GUTENBERG_*` scheduled settings
   requires editing `crontab` and rebuilding; `docker run -e` no longer
   affects scheduled runs.
2. **Slim entrypoint, keep runtime config.** Keep a checked-in
   `entrypoint.sh`, drop the matcher/loop, always run `crond` as root,
   generate the cron entry at startup from the environment. Preserves
   `MIRROR_CRON_SCHEDULE` / `GUTENBERG_*` overrides without a rebuild,
   but keeps an entrypoint file the reference avoids. Rejected by the
   user in favor of (1).

## Parts of the how, as decided

- **Dockerfile** (`debian:trixie-slim`): install `ca-certificates
  cronie python3 rsync tini` only; create `gutenberg` uid:gid 1000 with
  `--create-home --shell /usr/sbin/nologin`; `mkdir -p` the destination
  and `touch` `/var/log/gutenberg-mirror.log`, `chown 1000:1000` both;
  `COPY mirror-gutenberg.py /usr/local/bin/` (executable); `COPY
  crontab /etc/cron.d/gutenberg` + `chmod 0644`; `printf`-generate
  `cronie-init`:
  - with arguments: `exec /usr/local/bin/mirror-gutenberg.py "$@"`
  - otherwise: `mkdir -p` destination and log dir, `touch` + non-recursive
    `chown 1000:1000` destination and log file, `exec /usr/sbin/crond
    -n -x load`
  - Keep `ENV TZ=UTC` and `ENV GUTENBERG_DEST=/mnt/data/gutenberg`
    (documentation/default for one-off runs; the cron job's dest comes
    from the `crontab` file). No `USER`, no `VOLUME`, no `entrypoint.sh`.
  - `ENTRYPOINT ["/usr/bin/tini", "-v", "--", "/usr/local/bin/cronie-init"]`
- **`crontab`** (new, repo root, replacing `crontab/gutenberg`): `PATH=`
  line, then `15 4 * * * gutenberg /usr/local/bin/mirror-gutenberg.py
  >> /var/log/gutenberg-mirror.log 2>&1`, ending in a newline. No
  language filtering by default (call: preserve the script's default full
  mirror; enabling English-only is adding `GUTENBERG_ENGLISH_ONLY=1` /
  `GUTENBERG_INCLUDE_MIDDLE_ENGLISH=1` lines to this file and
  rebuilding). Host-side installs use `./mirror-gutenberg.py
  --print-cron` instead of a checked-in file.
- **`docker-compose.yml`**: one `gutenberg-mirror` service,
  `container_name`, `image: neofob/gutenberg-mirror:latest`,
  `build: .`, `restart: unless-stopped`, volume
  `"${GUTENBERG_HOST_DEST:-/mnt/data/gutenberg}:/mnt/data/gutenberg"`.
  Header comments document the host/container path split, baked
  schedule, and how to change settings (edit `crontab`, rebuild).
- **`default_settings.env`** (via the existing `.env` symlink): only
  `GUTENBERG_HOST_DEST=/mnt/gstore/mirror/gutenberg` (the user's current
  host path, preserved). The `GUTENBERG_ENGLISH_ONLY` /
  `GUTENBERG_INCLUDE_MIDDLE_ENGLISH` lines are removed — they would be
  silently ignored now.
- **`README.md` Docker section**: describe baked crontab, root `crond`,
  job as `gutenberg`, `cronie-init` bind-mount fix-up, one-off runs via
  arguments, and rebuild-to-change settings.
- **Tests**: rewrite `tests/test_docker.py` to assert the new shape
  (packages, `COPY crontab`, generated `cronie-init` containing the
  `crond -n -x load` exec and chown, `tini -v` entrypoint, no `USER` /
  `VOLUME` / `entrypoint.sh`; compose `build: .`, bind mount, no
  `environment:`/`user:`; crontab schedule/user/script/log redirect and
  trailing newline). Drop the entrypoint schedule-matcher tests.
  `tests/test_mirror_gutenberg.py` unchanged.

## Left to the builder

- Exact comment wording in the `Dockerfile` / `crontab` /
  `docker-compose.yml` headers.
- Whether to remove the stray untracked `.Dockerfile.swp` file.
