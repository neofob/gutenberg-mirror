#!/usr/bin/env bash
# mirror-gutenberg.sh — Mirror the official Project Gutenberg archive.
#
# Source: https://www.gutenberg.org/help/mirroring.html
#
# Uses rsync (as recommended upstream; wget/curl are not suitable because
# they must re-scan every file to find the few that changed). Two
# collections are mirrored into one tree, following the How-To's full
# crontab example:
#
#   main collection      gutenberg.pglaf.org::gutenberg      -> $DEST/
#   generated collection gutenberg.pglaf.org::gutenberg-epub -> $DEST/cache/epub
#
# The main sync excludes `cache/` so it never deletes the generated
# collection synced into that subdirectory. rsync.ibiblio.org is tried as
# a fallback if the primary host fails.
#
# Default destination: /mnt/data/gutenberg
#   ./mirror-gutenberg.sh
#   ./mirror-gutenberg.sh /path/to/destination
#   GUTENBERG_DEST=/path/to/destination ./mirror-gutenberg.sh
#
# Refresh daily, off-peak (see --print-cron). A full mirror is ~6M files;
# check https://www.gutenberg.org/dirs/metadata.json for current sizes.
#
# This script only downloads; it does not modify anything under $DEST
# except through rsync itself. Run it as a user who can write $DEST
# (on most systems: sudo, or make /mnt/data writable by the mirror user).

set -euo pipefail

DEFAULT_DEST="/mnt/data/gutenberg"
PRIMARY_HOST="${GUTENBERG_HOST:-gutenberg.pglaf.org}"
FALLBACK_HOST="${GUTENBERG_FALLBACK_HOST:-rsync.ibiblio.org}"
RSYNC_TIMEOUT="${GUTENBERG_RSYNC_TIMEOUT:-600}"
BWLIMIT="${GUTENBERG_BWLIMIT:-}"   # e.g. 500 (KiB/s); empty = unlimited

DEST=""
PRINT_CRON=0
MODE="both"                        # both | main | generated
DRY_RUN=0
DELETE=1
EXTRA_EXCLUDES=()                  # extra --exclude patterns, repeatable

log()  { printf '[%s] %s\n' "$(date '+%Y-%m-%d %H:%M:%S %Z')" "$*" >&2; }
die()  { log "ERROR: $*"; exit 1; }

usage() {
    cat <<EOF
Usage: $(basename "$0") [DEST] [OPTIONS]

Mirror the official Project Gutenberg archive with rsync.

Arguments:
  DEST                 Destination directory (default: $DEFAULT_DEST,
                       or \$GUTENBERG_DEST if set).

Options:
  --main-only          Mirror only the main collection (gutenberg).
  --generated-only     Mirror only the generated collection (gutenberg-epub).
  --no-delete          Do not delete files removed upstream (rsync
                       --delete is on by default, per upstream How-To).
  --dry-run            Show what would be transferred; change nothing.
  --bwlimit RATE       Limit bandwidth to RATE KiB/s.
  --exclude PATTERN    Extra rsync --exclude pattern (repeatable).
  --host HOST          Primary rsync host (default: $PRIMARY_HOST).
  --fallback-host HOST Fallback rsync host (default: $FALLBACK_HOST,
                       or empty to disable fallback).
  --print-cron         Print a sample crontab entry for this DEST and exit.
  -h, --help           Show this help and exit.

Environment:
  GUTENBERG_DEST, GUTENBERG_HOST, GUTENBERG_FALLBACK_HOST,
  GUTENBERG_BWLIMIT, GUTENBERG_RSYNC_TIMEOUT (seconds, default $RSYNC_TIMEOUT)

Examples:
  ./mirror-gutenberg.sh
  ./mirror-gutenberg.sh --dry-run
  ./mirror-gutenberg.sh --main-only --no-delete /mnt/data/gutenberg
  ./mirror-gutenberg.sh --print-cron
EOF
}

print_cron() {
    # Off-peak, twice-daily refresh as in the upstream example: main at
    # 04:15, generated at 16:15. Pick a different time to spread load.
    local self
    self="$(readlink -f -- "$0")"
    cat <<EOF
# Project Gutenberg mirror — main collection (04:15 daily)
15 4 * * * $self $DEST
# Project Gutenberg mirror — generated collection (16:15 daily)
# (Use --generated-only if you want the two on separate schedules; the
#  default script mirrors both, so a single entry above is sufficient.)
# 15 16 * * * $self --generated-only $DEST
EOF
}

# --- Argument parsing -------------------------------------------------------
while [[ $# -gt 0 ]]; do
    case "$1" in
        --main-only)      MODE="main"; shift ;;
        --generated-only) MODE="generated"; shift ;;
        --no-delete)      DELETE=0; shift ;;
        --dry-run)        DRY_RUN=1; shift ;;
        --bwlimit)
            [[ $# -ge 2 ]] || die "--bwlimit requires a RATE argument"
            BWLIMIT="$2"; shift 2 ;;
        --exclude)
            [[ $# -ge 2 ]] || die "--exclude requires a PATTERN argument"
            EXTRA_EXCLUDES+=("$2"); shift 2 ;;
        --host)
            [[ $# -ge 2 ]] || die "--host requires a HOST argument"
            PRIMARY_HOST="$2"; shift 2 ;;
        --fallback-host)
            [[ $# -ge 2 ]] || die "--fallback-host requires a HOST argument"
            FALLBACK_HOST="$2"; shift 2 ;;
        --print-cron)     PRINT_CRON=1; shift ;;
        -h|--help)        usage; exit 0 ;;
        -*)
            die "unknown option: $1 (see --help)" ;;
        *)
            [[ -z "$DEST" ]] || die "unexpected extra argument: $1"
            DEST="$1"; shift ;;
    esac
done

DEST="${DEST:-${GUTENBERG_DEST:-$DEFAULT_DEST}}"
if (( PRINT_CRON )); then
    print_cron
    exit 0
fi

# --- Safety checks ----------------------------------------------------------
command -v rsync >/dev/null 2>&1 \
    || die "rsync not found in PATH. Install it first (e.g. 'sudo apt install rsync')."

[[ "$DEST" = /* ]] || die "destination must be an absolute path: $DEST"
# Refuse destinations where a --delete sync could do serious damage.
case "$(realpath -m -- "$DEST")" in
    /|/home|/home/*|/mnt|/mnt/data|/var|/var/www|/data|/data/htdocs|~)
        die "refusing to mirror to unsafe destination: $DEST" ;;
esac
[[ "$DEST" != "$HOME" && "$(realpath -m -- "$DEST")" != "$HOME" ]] \
    || die "refusing to mirror to \$HOME: $DEST"
[[ ! -e "$DEST" || -d "$DEST" ]] || die "destination exists and is not a directory: $DEST"

# --- Locking: prevent overlapping runs (e.g. a slow first sync + cron) -----
LOCK_FILE="${XDG_RUNTIME_DIR:-/tmp}/gutenberg-mirror.lock"
exec 9>"$LOCK_FILE" || die "cannot open lock file: $LOCK_FILE"
flock -n 9 || die "another mirror run is already in progress (lock: $LOCK_FILE)"

# --- Sync helpers -----------------------------------------------------------
sync_collection() {
    local module="$1" target="$2"; shift 2
    local -a extra=("$@")
    local -a hosts=("$PRIMARY_HOST")
    [[ -n "$FALLBACK_HOST" && "$FALLBACK_HOST" != "$PRIMARY_HOST" ]] \
        && hosts+=("$FALLBACK_HOST")

    local -a rsync_args=(-avHS --timeout "$RSYNC_TIMEOUT" --partial)
    (( DELETE )) && rsync_args+=(--delete)
    (( DRY_RUN )) && rsync_args+=(--dry-run)
    [[ -n "$BWLIMIT" ]] && rsync_args+=(--bwlimit "$BWLIMIT")
    local ex
    for ex in "${extra[@]+"${extra[@]}"}"; do rsync_args+=(--exclude "$ex"); done
    for ex in "${EXTRA_EXCLUDES[@]+"${EXTRA_EXCLUDES[@]}"}"; do rsync_args+=(--exclude "$ex"); done

    local host
    for host in "${hosts[@]}"; do
        log "rsync $host::$module -> $target${DRY_RUN:+ (dry-run)}"
        if rsync "${rsync_args[@]}" "$host::$module" "$target"; then
            log "OK: $module from $host"
            return 0
        fi
        log "WARNING: rsync from $host failed for $module"
        [[ "${#hosts[@]}" -gt 1 && "$host" != "${hosts[-1]}" ]] \
            && log "Retrying $module from fallback host ${hosts[-1]}..."
    done
    log "FAILED: $module from all hosts"
    return 1
}

# --- Prepare destination ----------------------------------------------------
if (( ! DRY_RUN )); then
    case "$MODE" in
        main)      mkdir -p -- "$DEST" ;;
        generated) mkdir -p -- "$DEST/cache/epub" ;;
        *)         mkdir -p -- "$DEST/cache/epub" ;;
    esac
fi

# --- Run --------------------------------------------------------------------
status=0
if [[ "$MODE" = "both" || "$MODE" = "main" ]]; then
    # --exclude=cache: generated collection lives under cache/epub and
    # must not be removed by the main collection's --delete.
    sync_collection gutenberg "$DEST/" cache || status=1
fi
if [[ "$MODE" = "both" || "$MODE" = "generated" ]]; then
    sync_collection gutenberg-epub "$DEST/cache/epub/" || status=1
fi

if (( DRY_RUN )); then
    log "Dry run complete (no files changed)."
elif (( status == 0 )); then
    log "Mirror complete: $DEST"
else
    log "Mirror finished with errors (see output above)."
fi
exit "$status"
