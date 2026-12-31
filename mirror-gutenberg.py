#!/usr/bin/env python3
"""Mirror the official Project Gutenberg archive.

Source: https://www.gutenberg.org/help/mirroring.html

Uses rsync (as recommended upstream; wget/curl are not suitable because
they must re-scan every file to find the few that changed). Two
collections are mirrored into one tree, following the How-To's full
crontab example:

    main collection      gutenberg.pglaf.org::gutenberg      -> $DEST/
    generated collection gutenberg.pglaf.org::gutenberg-epub -> $DEST/cache/epub

The main sync excludes ``cache/`` so it never deletes the generated
collection synced into that subdirectory. rsync.ibiblio.org is tried as
a fallback if the primary host fails.

With --english-only, only books whose catalog Language includes ``en``
(exactly; multilingual books count) are mirrored. Add
--include-middle-english to also keep Middle English (``enm``) books;
it implies --english-only on its own. The script first downloads the
official pg_catalog.csv.gz (with urllib, from the Python standard
library), then passes rsync an --exclude-from list of non-English book
directories for each collection (main: digit hierarchy, e.g.
1/3/0/0/13000/; generated: 13000/). Books absent from the (weekly)
catalog are kept. If the catalog cannot be fetched or parsed, the
script aborts rather than mirroring everything. Shared top-level
directories (GUTINDEX, etext*/, images/, retired/) are still mirrored
as in full mode.

Default destination: /mnt/data/gutenberg
    ./mirror-gutenberg.py
    ./mirror-gutenberg.py /path/to/destination
    GUTENBERG_DEST=/path/to/destination ./mirror-gutenberg.py

Refresh daily, off-peak (see --print-cron). A full mirror is ~6M files;
check https://www.gutenberg.org/dirs/metadata.json for current sizes.

This script only downloads; it does not modify anything under $DEST
except through rsync itself. The only external command it invokes is
rsync. Run it as a user who can write $DEST (on most systems: sudo, or
make /mnt/data writable by the mirror user).
"""

import csv
import fcntl
import gzip
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime

DEFAULT_DEST = "/mnt/data/gutenberg"
DEFAULT_HOST = "gutenberg.pglaf.org"
DEFAULT_FALLBACK_HOST = "rsync.ibiblio.org"
DEFAULT_RSYNC_TIMEOUT = "600"
DEFAULT_CATALOG_URL = (
    "https://www.gutenberg.org/cache/epub/feeds/pg_catalog.csv.gz"
)
DEFAULT_CATALOG_UA = (
    "gutenberg-mirror/1.0 (rsync mirror; "
    "https://www.gutenberg.org/help/mirroring.html)"
)

TRUTHY_ENV = {"1", "yes", "YES", "true", "TRUE"}

# Resolved destinations a --delete sync must never be pointed at.
UNSAFE_DESTS = {
    "/",
    "/home",
    "/mnt",
    "/mnt/data",
    "/var",
    "/var/www",
    "/data",
    "/data/htdocs",
    "~",
}


class MirrorError(Exception):
    """Fatal error: log it and exit non-zero."""


class HelpRequested(Exception):
    """--help was given: usage has been printed; exit 0."""


@dataclass
class Config:
    dest: str = ""
    mode: str = "both"  # both | main | generated
    dry_run: bool = False
    delete: bool = True
    english_only: bool = False
    include_middle_english: bool = False
    catalog_url: str = DEFAULT_CATALOG_URL
    catalog_file: str = ""
    bwlimit: str = ""
    primary_host: str = DEFAULT_HOST
    fallback_host: str = DEFAULT_FALLBACK_HOST
    rsync_timeout: str = DEFAULT_RSYNC_TIMEOUT
    catalog_ua: str = DEFAULT_CATALOG_UA
    extra_excludes: list = field(default_factory=list)
    print_cron: bool = False


def _env_or(name, default):
    """Environment value, falling back to *default* when unset or empty.

    Mirrors bash ``${VAR:-default}``.
    """
    value = os.environ.get(name)
    return value if value else default


def _env_truthy(name):
    return os.environ.get(name) in TRUTHY_ENV


def _default_config():
    config = Config(
        primary_host=_env_or("GUTENBERG_HOST", DEFAULT_HOST),
        fallback_host=_env_or("GUTENBERG_FALLBACK_HOST", DEFAULT_FALLBACK_HOST),
        rsync_timeout=_env_or("GUTENBERG_RSYNC_TIMEOUT", DEFAULT_RSYNC_TIMEOUT),
        bwlimit=os.environ.get("GUTENBERG_BWLIMIT", ""),
        catalog_url=_env_or("GUTENBERG_CATALOG_URL", DEFAULT_CATALOG_URL),
        catalog_file=os.environ.get("GUTENBERG_CATALOG_FILE", ""),
        catalog_ua=_env_or("GUTENBERG_UA", DEFAULT_CATALOG_UA),
        english_only=_env_truthy("GUTENBERG_ENGLISH_ONLY"),
        include_middle_english=_env_truthy("GUTENBERG_INCLUDE_MIDDLE_ENGLISH"),
    )
    return config


def log(message):
    timestamp = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")
    print(f"[{timestamp}] {message}", file=sys.stderr, flush=True)


def usage(config):
    prog = os.path.basename(sys.argv[0])
    # Built-in defaults, shown whether or not the environment overrides
    # them (mirrors the DEFAULT_* constants used by _default_config()).
    env_settings = [
        ("GUTENBERG_DEST", DEFAULT_DEST),
        ("GUTENBERG_HOST", DEFAULT_HOST),
        ("GUTENBERG_FALLBACK_HOST", DEFAULT_FALLBACK_HOST),
        ("GUTENBERG_BWLIMIT", "unset (unlimited)"),
        ("GUTENBERG_RSYNC_TIMEOUT", DEFAULT_RSYNC_TIMEOUT),
        ("GUTENBERG_ENGLISH_ONLY", ""),
        ("GUTENBERG_INCLUDE_MIDDLE_ENGLISH", ""),
        ("GUTENBERG_CATALOG_URL", DEFAULT_CATALOG_URL),
        ("GUTENBERG_CATALOG_FILE", ""),
        ("GUTENBERG_UA", DEFAULT_CATALOG_UA),
    ]
    env_lines = "\n".join(
        f"  {name:<33} Default: {value if value else 'unset'}"
        for name, value in env_settings
    )
    return f"""\
Usage: {prog} [DEST] [OPTIONS]

Mirror the official Project Gutenberg archive with rsync.

Arguments:
  DEST                 Destination directory (default: {DEFAULT_DEST},
                       or $GUTENBERG_DEST if set).

Options:
  --main-only          Mirror only the main collection (gutenberg).
  --generated-only     Mirror only the generated collection (gutenberg-epub).
  --english-only       Mirror only books whose catalog Language includes
                       `en` (multilingual books count). Downloads
                       pg_catalog.csv.gz first; aborts if it cannot be
                       fetched or parsed. Implies --delete-excluded when
                       --delete is on, so previously mirrored non-English
                       books are pruned.
  --include-middle-english
                       Also keep Middle English (`enm`) books, in
                       addition to English. Implies --english-only.
  --catalog-url URL    Catalog download URL for --english-only
                       (default: {config.catalog_url}).
  --catalog-file FILE  Use a local catalog file (.csv or .csv.gz)
                       instead of downloading (for --english-only).
  --no-delete          Do not delete files removed upstream (rsync
                       --delete is on by default, per upstream How-To).
  --dry-run            Show what would be transferred; change nothing.
  --bwlimit RATE       Limit bandwidth to RATE KiB/s.
  --exclude PATTERN    Extra rsync --exclude pattern (repeatable).
  --host HOST          Primary rsync host (default: {config.primary_host}).
  --fallback-host HOST Fallback rsync host (default: {config.fallback_host},
                       or empty to disable fallback).
  --print-cron         Print a sample crontab entry for this DEST and exit.
  -h, --help           Show this help and exit.

Environment (all optional; defaults shown are used when unset):
{env_lines}
  GUTENBERG_BWLIMIT is in KiB/s; GUTENBERG_RSYNC_TIMEOUT is in seconds;
  GUTENBERG_ENGLISH_ONLY and GUTENBERG_INCLUDE_MIDDLE_ENGLISH enable
  their features when set to 1/yes/true.

Examples:
  ./{prog}
  ./{prog} --dry-run
  ./{prog} --english-only
  ./{prog} --english-only --include-middle-english
  ./{prog} --main-only --no-delete /mnt/data/gutenberg
  ./{prog} --print-cron
"""


def parse_args(argv):
    """Parse argv the way the original bash script did.

    Unknown options and missing option arguments are fatal (exit 1),
    as are extra positional arguments; the first positional is DEST.
    """
    config = _default_config()
    args = list(argv)
    i = 0

    _value_kinds = {
        "--catalog-url": "URL",
        "--catalog-file": "FILE",
        "--bwlimit": "RATE",
        "--exclude": "PATTERN",
        "--host": "HOST",
        "--fallback-host": "HOST",
    }

    def require_value(option):
        if i + 1 >= len(args):
            raise MirrorError(
                f"{option} requires a {_value_kinds[option]} argument"
            )
        return args[i + 1]

    while i < len(args):
        arg = args[i]
        if arg == "--main-only":
            config.mode = "main"
        elif arg == "--generated-only":
            config.mode = "generated"
        elif arg == "--english-only":
            config.english_only = True
        elif arg == "--include-middle-english":
            # "Middle English in addition to English": English-only
            # filtering is the baseline, so this flag implies it.
            config.include_middle_english = True
            config.english_only = True
        elif arg in ("--catalog-url", "--catalog-file", "--bwlimit",
                     "--exclude", "--host", "--fallback-host"):
            value = require_value(arg)
            i += 1
            if arg == "--catalog-url":
                config.catalog_url = value
            elif arg == "--catalog-file":
                config.catalog_file = value
            elif arg == "--bwlimit":
                config.bwlimit = value
            elif arg == "--exclude":
                config.extra_excludes.append(value)
            elif arg == "--host":
                config.primary_host = value
            else:
                config.fallback_host = value
        elif arg == "--no-delete":
            config.delete = False
        elif arg == "--dry-run":
            config.dry_run = True
        elif arg == "--print-cron":
            config.print_cron = True
        elif arg in ("-h", "--help"):
            print(usage(config))
            raise HelpRequested
        elif arg.startswith("-"):
            raise MirrorError(f"unknown option: {arg} (see --help)")
        else:
            if config.dest:
                raise MirrorError(f"unexpected extra argument: {arg}")
            config.dest = arg
        i += 1

    config.dest = config.dest or _env_or("GUTENBERG_DEST", DEFAULT_DEST)
    return config


def print_cron(config):
    # Off-peak, twice-daily refresh as in the upstream example: main at
    # 04:15, generated at 16:15. Pick a different time to spread load.
    self_path = os.path.realpath(__file__)
    flags = ""
    if config.english_only:
        flags += " --english-only"
    if config.include_middle_english:
        flags += " --include-middle-english"
    print(f"""\
# Project Gutenberg mirror — main collection (04:15 daily)
15 4 * * * {self_path}{flags} {config.dest}
# Project Gutenberg mirror — generated collection (16:15 daily)
# (Use --generated-only if you want the two on separate schedules; the
#  default script mirrors both, so a single entry above is sufficient.)
# 15 16 * * * {self_path} --generated-only{flags} {config.dest}""")


def _is_unsafe_dest(resolved):
    return resolved in UNSAFE_DESTS or resolved.startswith("/home/")


def check_safety(config):
    if shutil.which("rsync") is None:
        raise MirrorError(
            "rsync not found in PATH. Install it first "
            "(e.g. 'sudo apt install rsync')."
        )
    if not config.dest.startswith("/"):
        raise MirrorError(
            f"destination must be an absolute path: {config.dest}"
        )
    # os.path.realpath resolves without requiring existence (like realpath -m).
    resolved = os.path.realpath(config.dest)
    if _is_unsafe_dest(resolved):
        raise MirrorError(
            f"refusing to mirror to unsafe destination: {config.dest}"
        )
    home = os.environ.get("HOME", "")
    if home and (
        config.dest == home
        or resolved == home
        or resolved == os.path.realpath(home)
    ):
        raise MirrorError(f"refusing to mirror to $HOME: {config.dest}")
    if os.path.exists(config.dest) and not os.path.isdir(config.dest):
        raise MirrorError(
            f"destination exists and is not a directory: {config.dest}"
        )


def acquire_lock():
    """Hold a non-blocking flock for the whole run; return the file descriptor."""
    lock_file = os.path.join(
        os.environ.get("XDG_RUNTIME_DIR") or "/tmp", "gutenberg-mirror.lock"
    )
    try:
        fd = os.open(lock_file, os.O_RDWR | os.O_CREAT, 0o644)
    except OSError:
        raise MirrorError(f"cannot open lock file: {lock_file}")
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        raise MirrorError(
            f"another mirror run is already in progress (lock: {lock_file})"
        )
    return fd


def download_catalog(url, dest_path, user_agent):
    log(f"Downloading catalog: {url}")
    request = urllib.request.Request(url, headers={"User-Agent": user_agent})
    # curl --retry 3: up to three retries after the first attempt.
    last_error = None
    for attempt in range(4):
        try:
            with urllib.request.urlopen(request) as response:
                data = response.read()
            with open(dest_path, "wb") as fh:
                fh.write(data)
            return
        except (urllib.error.URLError, OSError) as exc:
            last_error = exc
            if attempt < 3:
                time.sleep(1)
    raise MirrorError(f"failed to download catalog from {url}") from last_error


def _main_pattern(book_id):
    # Every digit except the last becomes a directory, then the full ID
    # (e.g. 13000 -> 1/3/0/0/13000, 1342 -> 1/3/4/1342).
    if len(book_id) > 1:
        return "/".join(book_id[:-1]) + "/" + book_id + "/"
    return book_id + "/"


def _write_patterns(path, patterns):
    ordered = sorted(patterns, key=lambda p: int(p.rstrip("/").split("/")[-1]))
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(ordered) + "\n")


def parse_catalog(catalog_path, include_middle_english):
    """Return (main_patterns, generated_patterns) of non-English books.

    Fail-closed: any problem raises MirrorError, so the caller aborts
    before any rsync runs rather than mirroring everything by mistake.
    """
    try:
        with open(catalog_path, "rb") as fh:
            is_gzip = fh.read(2) == b"\x1f\x8b"
        opener = gzip.open if is_gzip else open
        kept = excluded = skipped = 0
        main_patterns, gen_patterns = [], []
        with opener(catalog_path, "rt", newline="", encoding="utf-8-sig") as fh:
            reader = csv.DictReader(fh)
            if "Text#" not in (reader.fieldnames or []) or \
                    "Language" not in reader.fieldnames:
                raise MirrorError(
                    "catalog is missing Text#/Language columns"
                )
            for row in reader:
                book_id = (row.get("Text#") or "").strip()
                if not book_id.isdigit():
                    skipped += 1
                    continue
                codes = {
                    c.strip().lower()
                    for c in re.split(r"[;,]", row.get("Language") or "")
                    if c.strip()
                }
                if "en" in codes or (
                    include_middle_english and "enm" in codes
                ):
                    kept += 1
                    continue
                excluded += 1
                main_patterns.append(_main_pattern(book_id))
                gen_patterns.append(book_id + "/")
    except MirrorError:
        raise
    except (OSError, csv.Error, UnicodeDecodeError) as exc:
        raise MirrorError(
            f"failed to build English-only exclude lists from catalog: {exc}"
        ) from exc
    if not kept or not excluded:
        raise MirrorError(
            "failed to build English-only exclude lists from catalog: "
            f"implausible catalog result: kept={kept} excluded={excluded}"
        )
    label = "English + Middle English" if include_middle_english else "English"
    log(
        f"English-only: {kept} {label}, {excluded} excluded, "
        f"{skipped} rows skipped (non-numeric ID)"
    )
    return main_patterns, gen_patterns


def build_language_excludes(config, workdir):
    """Build --exclude-from files of non-English book directories."""
    if config.catalog_file:
        if not os.path.isfile(config.catalog_file):
            raise MirrorError(
                f"catalog file not found: {config.catalog_file}"
            )
        catalog_path = config.catalog_file
    else:
        catalog_path = os.path.join(workdir, "catalog.csv.gz")
        download_catalog(config.catalog_url, catalog_path, config.catalog_ua)

    main_out = os.path.join(workdir, "exclude-main.txt")
    generated_out = os.path.join(workdir, "exclude-generated.txt")
    main_patterns, gen_patterns = parse_catalog(
        catalog_path, config.include_middle_english
    )
    _write_patterns(main_out, main_patterns)
    _write_patterns(generated_out, gen_patterns)
    return main_out, generated_out


def build_rsync_args(config, exclude_from, extra_excludes):
    args = ["-avHS", "--timeout", config.rsync_timeout, "--partial"]
    if config.delete:
        args.append("--delete")
        # --delete alone protects excluded files; --delete-excluded
        # prunes non-English books mirrored by an earlier full run.
        if exclude_from:
            args.append("--delete-excluded")
    if config.dry_run:
        args.append("--dry-run")
    if exclude_from:
        args += ["--exclude-from", exclude_from]
    if config.bwlimit:
        args += ["--bwlimit", config.bwlimit]
    for pattern in list(extra_excludes) + list(config.extra_excludes):
        args += ["--exclude", pattern]
    return args


def sync_collection(config, module, target, exclude_from, extra_excludes=()):
    hosts = [config.primary_host]
    if config.fallback_host and config.fallback_host != config.primary_host:
        hosts.append(config.fallback_host)

    args = build_rsync_args(config, exclude_from, extra_excludes)
    for host in hosts:
        suffix = " (dry-run)" if config.dry_run else ""
        log(f"rsync {host}::{module} -> {target}{suffix}")
        try:
            result = subprocess.run(
                ["rsync", *args, f"{host}::{module}", target]
            )
            returncode = result.returncode
        except OSError:
            returncode = 1
        if returncode == 0:
            log(f"OK: {module} from {host}")
            return True
        log(f"WARNING: rsync from {host} failed for {module}")
        if len(hosts) > 1 and host != hosts[-1]:
            log(f"Retrying {module} from fallback host {hosts[-1]}...")
    log(f"FAILED: {module} from all hosts")
    return False


def prepare_destination(config):
    if config.dry_run:
        return
    if config.mode == "main":
        os.makedirs(config.dest, exist_ok=True)
    else:
        os.makedirs(os.path.join(config.dest, "cache", "epub"), exist_ok=True)


def run_mirror(config):
    if config.english_only:
        with tempfile.TemporaryDirectory(
            prefix="gutenberg-mirror.",
            dir=os.environ.get("TMPDIR") or "/tmp",
        ) as workdir:
            main_exclude_from, generated_exclude_from = (
                build_language_excludes(config, workdir)
            )
            return _run_syncs(
                config, main_exclude_from, generated_exclude_from
            )
    return _run_syncs(config, "", "")


def _run_syncs(config, main_exclude_from, generated_exclude_from):
    prepare_destination(config)
    status = 0
    if config.mode in ("both", "main"):
        # --exclude=cache: generated collection lives under cache/epub and
        # must not be removed by the main collection's --delete.
        if not sync_collection(
            config, "gutenberg", config.dest + "/",
            main_exclude_from, ("cache",),
        ):
            status = 1
    if config.mode in ("both", "generated"):
        if not sync_collection(
            config, "gutenberg-epub",
            os.path.join(config.dest, "cache", "epub") + "/",
            generated_exclude_from,
        ):
            status = 1
    if config.dry_run:
        log("Dry run complete (no files changed).")
    elif status == 0:
        log(f"Mirror complete: {config.dest}")
    else:
        log("Mirror finished with errors (see output above).")
    return status


def main(argv=None):
    try:
        config = parse_args(sys.argv[1:] if argv is None else argv)
    except HelpRequested:
        return 0
    except MirrorError as exc:
        log(f"ERROR: {exc}")
        return 1

    if config.print_cron:
        print_cron(config)
        return 0

    try:
        check_safety(config)
    except MirrorError as exc:
        log(f"ERROR: {exc}")
        return 1

    try:
        lock_fd = acquire_lock()
    except MirrorError as exc:
        log(f"ERROR: {exc}")
        return 1

    try:
        return run_mirror(config)
    except MirrorError as exc:
        log(f"ERROR: {exc}")
        return 1
    finally:
        os.close(lock_fd)


if __name__ == "__main__":
    sys.exit(main())
