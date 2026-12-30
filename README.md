# Project Gutenberg Mirror

A local mirror of the official [Project Gutenberg](https://www.gutenberg.org/)
archive, created with `rsync` following the upstream
[Mirroring How-To](https://www.gutenberg.org/help/mirroring.html).
The mirror is downloaded as-is and is refreshed incrementally — re-running
the script only transfers files that were added or changed upstream.

> Current scope: this repository implements the **mirroring (download)**
> step only. `AGENTS.md` describes longer-term agent roles for processing,
> metadata, and validation, but no code for those stages exists yet.
> The script never modifies files under the destination except through
> `rsync` itself.

## Requirements

| Tool | Needed for |
|------|-----------|
| `rsync` | All runs |
| `python3`, `curl` | Only `--english-only` (catalog download/parse) |
| `bash`, `flock`, `realpath` | Script internals (standard on Linux) |

The destination (default `/mnt/data/gutenberg`) must be writable by the
user running the script — e.g. run with `sudo`, or make the parent
directory writable by a dedicated mirror user. Check the current
collection size at
[https://www.gutenberg.org/dirs/metadata.json](https://www.gutenberg.org/dirs/metadata.json);
the full archive is several million files and on the order of 2 TB.

## Quick start

```bash
# Full mirror into the default destination (/mnt/data/gutenberg)
./mirror-gutenberg.sh

# Preview what would be transferred, changing nothing
./mirror-gutenberg.sh --dry-run

# English only
./mirror-gutenberg.sh --english-only

# English plus Middle English
./mirror-gutenberg.sh --english-only --include-middle-english
```

Run it from the repository root (the script is executable and self-contained).

## Usage

```
Usage: mirror-gutenberg.sh [DEST] [OPTIONS]
```

`DEST` is an absolute destination directory (default `/mnt/data/gutenberg`,
or `$GUTENBERG_DEST`).

| Option | Meaning |
|--------|---------|
| `--main-only` | Mirror only the main collection (`gutenberg`). |
| `--generated-only` | Mirror only the generated collection (`gutenberg-epub`). |
| `--english-only` | Keep only books whose catalog `Language` includes `en` (multilingual books count). Downloads `pg_catalog.csv.gz` first; aborts if it cannot be fetched or parsed. Implies `--delete-excluded` when `--delete` is on, so previously mirrored non-English books are pruned. |
| `--include-middle-english` | Also keep Middle English (`enm`) books, in addition to English. Implies `--english-only`. |
| `--catalog-url URL` | Catalog download URL for `--english-only`. |
| `--catalog-file FILE` | Use a local catalog file (`.csv` or `.csv.gz`) instead of downloading. |
| `--no-delete` | Do not delete files removed upstream (`rsync --delete` is on by default, per the upstream How-To). |
| `--dry-run` | Show what would be transferred; change nothing. |
| `--bwlimit RATE` | Limit bandwidth to `RATE` KiB/s. |
| `--exclude PATTERN` | Extra rsync `--exclude` pattern (repeatable). |
| `--host HOST` | Primary rsync host (default `gutenberg.pglaf.org`). |
| `--fallback-host HOST` | Fallback rsync host (default `rsync.ibiblio.org`; pass an empty value to disable). |
| `--print-cron` | Print a sample crontab entry for this destination and exit. |
| `-h`, `--help` | Show help and exit. |

Environment variables (all optional):

| Variable | Default |
|----------|---------|
| `GUTENBERG_DEST` | `/mnt/data/gutenberg` |
| `GUTENBERG_HOST` | `gutenberg.pglaf.org` |
| `GUTENBERG_FALLBACK_HOST` | `rsync.ibiblio.org` |
| `GUTENBERG_BWLIMIT` | unlimited |
| `GUTENBERG_RSYNC_TIMEOUT` | `600` seconds |
| `GUTENBERG_ENGLISH_ONLY` | unset (`1`/`yes`/`true`) |
| `GUTENBERG_INCLUDE_MIDDLE_ENGLISH` | unset (`1`/`yes`/`true`) |
| `GUTENBERG_CATALOG_URL` | `https://www.gutenberg.org/cache/epub/feeds/pg_catalog.csv.gz` |
| `GUTENBERG_CATALOG_FILE` | unset |
| `GUTENBERG_UA` | `gutenberg-mirror/1.0 (rsync mirror; …)` |

## How it works

Two upstream collections are mirrored into one tree, following the
How-To's crontab example:

```
gutenberg.pglaf.org::gutenberg       -> <DEST>/
gutenberg.pglaf.org::gutenberg-epub  -> <DEST>/cache/epub/
```

- rsync is used (not `wget`/`curl`), with `-avHS --timeout 600 --partial`
  and `--delete`. If the primary host fails, the fallback host is tried.
- The main sync excludes `cache/` so its `--delete` never removes the
  generated collection synced into that subdirectory.
- Runs are serialized with `flock`, and destinations such as `/`, `/mnt`,
  `/mnt/data`, and `$HOME` are refused as a safety guard against
  destructive `--delete` runs.
- English-only filtering is applied *before* syncing: the script parses
  the official catalog and passes rsync an `--exclude-from` list of
  non-English book directories (main tree: digit hierarchy, e.g.
  `1/3/0/0/13000/`; generated: `13000/`). Books missing from the
  (weekly) catalog are kept; if the catalog cannot be fetched or parsed,
  the script aborts rather than mirroring everything. Shared top-level
  directories (`GUTINDEX`, `etext*/`, `images/`, `retired/`) are still
  mirrored in this mode.

## Scheduling

Refresh daily, off-peak. Generate a crontab entry for the current
checkout and destination:

```bash
./mirror-gutenberg.sh --print-cron
```

A checked-in example is in `crontab/gutenberg` (install with
`crontab crontab/gutenberg`); regenerate it if this repository moves,
since it hard-codes the script's path.

## Testing

```bash
./tests/test_mirror_gutenberg.sh
```

The suite runs the real script against a **stub `rsync`** on `PATH` and a
small fixture catalog — no network access is needed. It snapshots the
arguments and `--exclude-from` contents the script would use and asserts,
among other things:

- exclude patterns for 1-, 2-, 4-, and 5-digit book IDs in both trees;
- `en`, multilingual `de; en`, and `enm` / `fr; enm` handling with and
  without `--include-middle-english`;
- `--delete-excluded` present only with `--delete` in language-filtered
  mode, and no filtering at all in default mode;
- fail-closed behavior: a missing or empty catalog exits non-zero and
  `rsync` is never invoked;
- `--print-cron` propagation of the language flags.

It prints `passed=N failed=M` and exits non-zero on any failure.
A manual smoke check is `./mirror-gutenberg.sh --help` and
`bash -n mirror-gutenberg.sh`. A real `--dry-run` against the upstream
servers is also possible, but it scans the full remote tree and is slow.

## Repository layout

```
mirror-gutenberg.sh   The mirror script
tests/                Offline test suite for the script
crontab/gutenberg     Sample crontab entry
AGENTS.md             Agent roles and workflow for this project
LICENSE               GNU Affero General Public License v3
```

## License

GNU Affero General Public License v3 — see [LICENSE](LICENSE). The
mirrored Project Gutenberg contents themselves remain under their own
(respective public-domain / Project Gutenberg) terms.
