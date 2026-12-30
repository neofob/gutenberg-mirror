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
# With --english-only, only books whose catalog Language includes `en`
# (exactly; multilingual books count) are mirrored. Add
# --include-middle-english to also keep Middle English (`enm`) books;
# it implies --english-only on its own. The script first downloads the
# official pg_catalog.csv.gz,
# then passes rsync an --exclude-from list of non-English book
# directories for each collection (main: digit hierarchy, e.g.
# 1/3/0/0/13000/; generated: 13000/). Books absent from the (weekly)
# catalog are kept. If the catalog cannot be fetched or parsed, the
# script aborts rather than mirroring everything. Requires python3 and
# curl (only in this mode). Shared top-level directories (GUTINDEX,
# etext*/, images/, retired/) are still mirrored as in full mode.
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
CATALOG_URL="${GUTENBERG_CATALOG_URL:-https://www.gutenberg.org/cache/epub/feeds/pg_catalog.csv.gz}"
CATALOG_FILE="${GUTENBERG_CATALOG_FILE:-}"  # local catalog (.csv or .csv.gz); skips download
CATALOG_UA="${GUTENBERG_UA:-gutenberg-mirror/1.0 (rsync mirror; https://www.gutenberg.org/help/mirroring.html)}"
ENGLISH_ONLY=0
case "${GUTENBERG_ENGLISH_ONLY:-}" in 1|yes|YES|true|TRUE) ENGLISH_ONLY=1 ;; esac
INCLUDE_MIDDLE_ENGLISH=0
case "${GUTENBERG_INCLUDE_MIDDLE_ENGLISH:-}" in 1|yes|YES|true|TRUE) INCLUDE_MIDDLE_ENGLISH=1 ;; esac

DEST=""
PRINT_CRON=0
MODE="both"                        # both | main | generated
DRY_RUN=0
DELETE=1
EXTRA_EXCLUDES=()                  # extra --exclude patterns, repeatable
MAIN_EXCLUDE_FROM=""               # set by build_language_excludes()
GENERATED_EXCLUDE_FROM=""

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
  --english-only       Mirror only books whose catalog Language includes
                       \`en\` (multilingual books count). Downloads
                       pg_catalog.csv.gz first; aborts if it cannot be
                       fetched or parsed. Requires python3 and curl.
                       Implies --delete-excluded when --delete is on,
                       so previously mirrored non-English books are pruned.
  --include-middle-english
                       Also keep Middle English (\`enm\`) books, in
                       addition to English. Implies --english-only.
  --catalog-url URL    Catalog download URL for --english-only
                       (default: $CATALOG_URL).
  --catalog-file FILE  Use a local catalog file (.csv or .csv.gz)
                       instead of downloading (for --english-only).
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
  GUTENBERG_BWLIMIT, GUTENBERG_RSYNC_TIMEOUT (seconds, default $RSYNC_TIMEOUT),
  GUTENBERG_ENGLISH_ONLY (1/yes/true), GUTENBERG_INCLUDE_MIDDLE_ENGLISH
  (1/yes/true), GUTENBERG_CATALOG_URL,
  GUTENBERG_CATALOG_FILE, GUTENBERG_UA

Examples:
  ./mirror-gutenberg.sh
  ./mirror-gutenberg.sh --dry-run
  ./mirror-gutenberg.sh --english-only
  ./mirror-gutenberg.sh --english-only --include-middle-english
  ./mirror-gutenberg.sh --main-only --no-delete /mnt/data/gutenberg
  ./mirror-gutenberg.sh --print-cron
EOF
}

print_cron() {
    # Off-peak, twice-daily refresh as in the upstream example: main at
    # 04:15, generated at 16:15. Pick a different time to spread load.
    local self flags=""
    self="$(readlink -f -- "$0")"
    (( ENGLISH_ONLY )) && flags=" --english-only"
    (( INCLUDE_MIDDLE_ENGLISH )) && flags="$flags --include-middle-english"
    cat <<EOF
# Project Gutenberg mirror — main collection (04:15 daily)
15 4 * * * $self$flags $DEST
# Project Gutenberg mirror — generated collection (16:15 daily)
# (Use --generated-only if you want the two on separate schedules; the
#  default script mirrors both, so a single entry above is sufficient.)
# 15 16 * * * $self --generated-only$flags $DEST
EOF
}

# --- Argument parsing -------------------------------------------------------
while [[ $# -gt 0 ]]; do
    case "$1" in
        --main-only)      MODE="main"; shift ;;
        --generated-only) MODE="generated"; shift ;;
        --english-only)   ENGLISH_ONLY=1; shift ;;
        --include-middle-english)
            # "Middle English in addition to English": English-only
            # filtering is the baseline, so this flag implies it.
            INCLUDE_MIDDLE_ENGLISH=1 ENGLISH_ONLY=1; shift ;;
        --catalog-url)
            [[ $# -ge 2 ]] || die "--catalog-url requires a URL argument"
            CATALOG_URL="$2"; shift 2 ;;
        --catalog-file)
            [[ $# -ge 2 ]] || die "--catalog-file requires a FILE argument"
            CATALOG_FILE="$2"; shift 2 ;;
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

# Build --exclude-from files of non-English book directories from the
# official catalog. Fail-closed: any fetch/parse problem aborts before
# any rsync runs, rather than mirroring everything by mistake.
build_language_excludes() {
    command -v python3 >/dev/null 2>&1 || die "python3 is required for --english-only"
    WORKDIR="$(mktemp -d "${TMPDIR:-/tmp}/gutenberg-mirror.XXXXXX")" \
        || die "cannot create temp directory"
    trap 'rm -rf -- "$WORKDIR"' EXIT

    local catalog_path="$WORKDIR/catalog.csv.gz"
    if [[ -n "$CATALOG_FILE" ]]; then
        [[ -f "$CATALOG_FILE" ]] || die "catalog file not found: $CATALOG_FILE"
        catalog_path="$CATALOG_FILE"
    else
        command -v curl >/dev/null 2>&1 || die "curl is required for --english-only"
        log "Downloading catalog: $CATALOG_URL"
        curl -fsSL --retry 3 -A "$CATALOG_UA" -o "$catalog_path" "$CATALOG_URL" \
            || die "failed to download catalog from $CATALOG_URL"
    fi

    MAIN_EXCLUDE_FROM="$WORKDIR/exclude-main.txt"
    GENERATED_EXCLUDE_FROM="$WORKDIR/exclude-generated.txt"
    python3 - "$catalog_path" "$MAIN_EXCLUDE_FROM" "$GENERATED_EXCLUDE_FROM" \
        "$(( INCLUDE_MIDDLE_ENGLISH ))" <<'PY' \
        || die "failed to build English-only exclude lists from catalog"
import csv, gzip, re, sys

catalog_path, main_out, generated_out = sys.argv[1:4]
include_middle_english = sys.argv[4] == "1"
# Accept both .csv and .csv.gz (detect by magic bytes, not extension).
with open(catalog_path, "rb") as fh:
    is_gzip = fh.read(2) == b"\x1f\x8b"
opener = gzip.open if is_gzip else open
kept = excluded = skipped = 0
main_patterns, gen_patterns = [], []
with opener(catalog_path, "rt", newline="", encoding="utf-8-sig") as fh:
    reader = csv.DictReader(fh)
    if "Text#" not in (reader.fieldnames or []) or "Language" not in reader.fieldnames:
        sys.exit("catalog is missing Text#/Language columns")
    for row in reader:
        book_id = (row.get("Text#") or "").strip()
        if not book_id.isdigit():
            skipped += 1
            continue
        codes = {c.strip().lower() for c in re.split(r"[;,]", row.get("Language") or "") if c.strip()}
        if "en" in codes or (include_middle_english and "enm" in codes):
            kept += 1
            continue
        excluded += 1
        # Main tree: every digit except the last becomes a directory,
        # then the full ID (e.g. 13000 -> 1/3/0/0/13000, 1342 -> 1/3/4/1342).
        prefix, rest = book_id[:-1], book_id
        main_patterns.append("/".join(prefix) + "/" + rest + "/" if prefix else rest + "/")
        gen_patterns.append(rest + "/")
if not kept or not excluded:
    sys.exit(f"implausible catalog result: kept={kept} excluded={excluded}")
for path, patterns in ((main_out, main_patterns), (generated_out, gen_patterns)):
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(sorted(patterns, key=lambda p: int(p.rstrip("/").split("/")[-1]))) + "\n")
label = "English + Middle English" if include_middle_english else "English"
print(f"English-only: {kept} {label}, {excluded} excluded, {skipped} rows skipped (non-numeric ID)", file=sys.stderr)
PY
}

# --- Sync helpers -----------------------------------------------------------
sync_collection() {
    local module="$1" target="$2" exclude_from="${3:-}"; shift 3
    local -a extra=("$@")
    local -a hosts=("$PRIMARY_HOST")
    [[ -n "$FALLBACK_HOST" && "$FALLBACK_HOST" != "$PRIMARY_HOST" ]] \
        && hosts+=("$FALLBACK_HOST")

    local -a rsync_args=(-avHS --timeout "$RSYNC_TIMEOUT" --partial)
    if (( DELETE )); then
        rsync_args+=(--delete)
        # --delete alone protects excluded files; --delete-excluded
        # prunes non-English books mirrored by an earlier full run.
        [[ -n "$exclude_from" ]] && rsync_args+=(--delete-excluded)
    fi
    (( DRY_RUN )) && rsync_args+=(--dry-run)
    [[ -n "$exclude_from" ]] && rsync_args+=(--exclude-from "$exclude_from")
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

if (( ENGLISH_ONLY )); then
    build_language_excludes
fi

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
    sync_collection gutenberg "$DEST/" "${MAIN_EXCLUDE_FROM:-}" cache || status=1
fi
if [[ "$MODE" = "both" || "$MODE" = "generated" ]]; then
    sync_collection gutenberg-epub "$DEST/cache/epub/" "${GENERATED_EXCLUDE_FROM:-}" || status=1
fi

if (( DRY_RUN )); then
    log "Dry run complete (no files changed)."
elif (( status == 0 )); then
    log "Mirror complete: $DEST"
else
    log "Mirror finished with errors (see output above)."
fi
exit "$status"
