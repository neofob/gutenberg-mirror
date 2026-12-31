#!/usr/bin/env python3
"""Offline tests for mirror-gutenberg.py.

Runs the real script against a stub ``rsync`` on ``PATH`` that logs its
arguments and snapshots ``--exclude-from`` file contents into the log.
A stub ``curl`` that fails if invoked proves the script only calls
rsync as an external command (catalog download uses urllib). No network
access is needed except for the local-HTTP-server download test.
"""

import fcntl
import gzip
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "mirror-gutenberg.py"

CATALOG_CSV = """\
Text#,Type,Issued,Title,Language,Authors,Subjects,LoCC,Bookshelves
1,Text,1971-12-01,Declaration,en,Jefferson,History,E201,Politics
1342,Text,1998-01-01,Shelley Poems,en,Shelley,Poetry,PR,Poetry
417,Text,1999-01-01,Luther,de; en,Luther,Religion,BX,Religion
13000,Text,2000-01-01,Livre Francais,fr,Doe,Novel,F,Novels
5,Text,1972-01-01,Non English Five,fr,Doe,History,F,History
12,Text,1973-01-01,Non English Twelve,de,Doe,History,F,History
999,Text,1974-01-01,Non English Nine Hundred,es,Doe,History,F,History
2600,Text,1975-01-01,Middle English Text,enm,Chaucer,Poetry,PR,Poetry
777,Text,1976-01-01,Mixed Middle English,fr; enm,Doe,Poetry,PR,Poetry
"""

RSYNC_STUB = """\
#!/usr/bin/env bash
echo "RSYNC-CALLED: $*" >> "$STUB_LOG"
prev=""
for arg in "$@"; do
    if [[ "$prev" = "--exclude-from" ]]; then
        echo "--- exclude-from: $arg ---" >> "$STUB_LOG"
        cat -- "$arg" >> "$STUB_LOG" 2>/dev/null || echo "(unreadable)" >> "$STUB_LOG"
    fi
    prev="$arg"
done
if [[ -n "${STUB_FAIL_PATTERN:-}" && "$*" == *"$STUB_FAIL_PATTERN"* ]]; then
    exit 23
fi
exit 0
"""

CURL_STUB = """\
#!/usr/bin/env bash
echo "CURL-CALLED: $*" >> "$STUB_CURL_LOG"
exit 1
"""


class MirrorGutenbergTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.catalog = self.root / "catalog.csv"
        self.catalog.write_text(CATALOG_CSV, encoding="utf-8")
        self.stub_log = self.root / "calls.log"
        self.curl_log = self.root / "curl.log"
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        for name, body in (("rsync", RSYNC_STUB), ("curl", CURL_STUB)):
            stub = bin_dir / name
            stub.write_text(body, encoding="utf-8")
            stub.chmod(0o755)
        self.bin_dir = bin_dir
        self.dest = self.root / "dest"
        (self.root / "runtime").mkdir()

    def tearDown(self):
        self._tmp.cleanup()

    def run_script(self, *args, env_extra=None):
        self.stub_log.unlink(missing_ok=True)
        self.curl_log.unlink(missing_ok=True)
        env = {k: v for k, v in os.environ.items()
               if not k.startswith("GUTENBERG_")}
        env["PATH"] = f"{self.bin_dir}:{env['PATH']}"
        env["STUB_LOG"] = str(self.stub_log)
        env["STUB_CURL_LOG"] = str(self.curl_log)
        env["XDG_RUNTIME_DIR"] = str(self.root / "runtime")
        env["STUB_FAIL_PATTERN"] = ""
        if env_extra:
            env.update(env_extra)
        return subprocess.run(
            [str(SCRIPT), *[str(a) for a in args]],
            capture_output=True, text=True, env=env,
        )

    def log_text(self):
        self.assertTrue(self.stub_log.exists(), "rsync stub was not called")
        return self.stub_log.read_text(encoding="utf-8")

    def assert_excluded(self, *patterns):
        lines = self.log_text().splitlines()
        for pattern in patterns:
            self.assertIn(pattern, lines,
                          f"expected exact exclude line: {pattern!r}")

    def assert_not_excluded(self, *patterns):
        lines = self.log_text().splitlines()
        for pattern in patterns:
            self.assertNotIn(pattern, lines,
                             f"unexpected exclude line: {pattern!r}")

    # 1. English-only exclude patterns, both trees.
    def test_english_only_excludes(self):
        result = self.run_script(
            self.dest, "--english-only", "--catalog-file", self.catalog)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_excluded(
            "1/3/0/0/13000/", "13000/",          # 5-digit id
            "1/12/", "12/",                       # 2-digit id
            "5/",                                  # 1-digit id
            "9/9/999/",                            # 3-digit id
            "2600/",                               # enm excluded by default
            "7/7/777/",                            # fr;enm excluded
        )
        self.assert_not_excluded(
            "1342/", "1/3/4/1342/",               # en kept
            "417/", "4/1/7/417/",                 # de;en multilingual kept
        )
        self.assertEqual(self.log_text().count("--- exclude-from:"), 2)
        self.assertIn("--delete-excluded", self.log_text())
        self.assertFalse(self.curl_log.exists(), "curl must not be called")

    # 2. --no-delete: no --delete-excluded, no --delete.
    def test_english_only_no_delete(self):
        result = self.run_script(
            self.dest, "--english-only", "--no-delete",
            "--catalog-file", self.catalog)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("--delete", self.log_text())

    # 3. Default mode: no filtering at all.
    def test_default_mode_no_filtering(self):
        result = self.run_script(self.dest)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("exclude-from", self.log_text())
        self.assertNotIn("--delete-excluded", self.log_text())
        self.assertIn("gutenberg.pglaf.org::gutenberg", self.log_text())
        self.assertIn("gutenberg.pglaf.org::gutenberg-epub", self.log_text())
        self.assertIn(f"{self.dest}/", self.log_text())
        self.assertTrue((self.dest / "cache" / "epub").is_dir())

    # 4-5. Fail closed: missing / unusable catalog, rsync never called.
    def test_missing_catalog_fails_closed(self):
        result = self.run_script(
            self.dest, "--english-only",
            "--catalog-file", self.root / "nope.csv")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.stub_log.exists())

    def test_empty_catalog_fails_closed(self):
        empty = self.root / "empty.csv"
        empty.write_text("Text#,Language\n", encoding="utf-8")
        result = self.run_script(
            self.dest, "--english-only", "--catalog-file", empty)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.stub_log.exists())

    def test_catalog_missing_columns_fails_closed(self):
        bad = self.root / "bad.csv"
        bad.write_text("Title,Language\nFoo,en\n", encoding="utf-8")
        result = self.run_script(
            self.dest, "--english-only", "--catalog-file", bad)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.stub_log.exists())

    # 6-9. --print-cron flag propagation.
    def test_print_cron_english_only(self):
        result = self.run_script("--print-cron", "--english-only", self.dest)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--english-only", result.stdout)
        self.assertIn(str(SCRIPT), result.stdout)
        self.assertIn(str(self.dest), result.stdout)
        self.assertFalse(self.stub_log.exists())

    def test_print_cron_include_middle_english(self):
        result = self.run_script(
            "--print-cron", "--english-only", "--include-middle-english",
            self.dest)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--include-middle-english", result.stdout)

    # 7-8. Middle English handling.
    def test_include_middle_english_keeps_enm(self):
        result = self.run_script(
            self.dest, "--english-only", "--include-middle-english",
            "--catalog-file", self.catalog)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_not_excluded("2600/", "2/6/2600/", "777/", "7/7/777/")
        self.assert_excluded("1/3/0/0/13000/", "13000/")

    def test_include_middle_english_alone_implies_english_only(self):
        result = self.run_script(
            self.dest, "--include-middle-english",
            "--catalog-file", self.catalog)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("exclude-from", self.log_text())
        self.assert_excluded("13000/")
        self.assert_not_excluded("2600/")

    # Catalog format: gzipped (magic bytes), non-numeric rows skipped.
    def test_gzip_catalog(self):
        gz = self.root / "catalog.csv.gz"
        with gzip.open(gz, "wt", encoding="utf-8") as fh:
            fh.write(CATALOG_CSV.replace(
                "1,Text,1971-12-01", "abc,Text,1971-12-01\n"
                "1,Text,1971-12-01"))
        result = self.run_script(
            self.dest, "--english-only", "--catalog-file", gz)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_excluded("13000/")
        self.assertIn("1 rows skipped", result.stderr)

    # Catalog download via urllib from a local server (no curl).
    def test_catalog_download_via_http(self):
        payload = gzip.compress(CATALOG_CSV.encode("utf-8"))
        seen_user_agents = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                seen_user_agents.append(self.headers.get("User-Agent"))
                self.send_response(200)
                self.send_header("Content-Type", "application/gzip")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            url = f"http://127.0.0.1:{server.server_port}/pg_catalog.csv.gz"
            result = self.run_script(
                self.dest, "--english-only", "--catalog-url", url)
        finally:
            server.shutdown()
            thread.join()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_excluded("13000/")
        self.assertFalse(self.curl_log.exists(), "curl must not be called")
        self.assertIn("gutenberg-mirror/1.0", seen_user_agents[0])

    def test_catalog_download_failure_fails_closed(self):
        result = self.run_script(
            self.dest, "--english-only",
            "--catalog-url", "http://127.0.0.1:9/pg_catalog.csv.gz")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.stub_log.exists())

    # Fallback host, and failure when all hosts fail.
    def test_fallback_host_on_primary_failure(self):
        result = self.run_script(
            self.dest,
            env_extra={"STUB_FAIL_PATTERN": "gutenberg.pglaf.org"})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("rsync.ibiblio.org::gutenberg", self.log_text())
        self.assertIn("rsync.ibiblio.org::gutenberg-epub", self.log_text())
        self.assertIn("Retrying gutenberg from fallback host",
                      result.stderr)

    def test_all_hosts_fail_exits_nonzero(self):
        result = self.run_script(
            self.dest, env_extra={"STUB_FAIL_PATTERN": "gutenberg"})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("FAILED:", result.stderr)

    # Collection selection and rsync option pass-through.
    def test_main_only(self):
        result = self.run_script(self.dest, "--main-only")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.log_text().count("RSYNC-CALLED:"), 1)
        self.assertIn("::gutenberg ", self.log_text())
        self.assertIn("--exclude cache", self.log_text())
        self.assertFalse((self.dest / "cache" / "epub").exists())

    def test_generated_only(self):
        result = self.run_script(self.dest, "--generated-only")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.log_text().count("RSYNC-CALLED:"), 1)
        self.assertIn("::gutenberg-epub", self.log_text())
        self.assertTrue((self.dest / "cache" / "epub").is_dir())

    def test_dry_run_changes_nothing(self):
        result = self.run_script(self.dest, "--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--dry-run", self.log_text())
        self.assertFalse(self.dest.exists())

    def test_bwlimit_exclude_host_and_no_fallback(self):
        result = self.run_script(
            self.dest, "--bwlimit", "500", "--exclude", "*.tmp",
            "--host", "primary.example", "--fallback-host", "")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--bwlimit 500", self.log_text())
        self.assertIn("--exclude *.tmp", self.log_text())
        self.assertIn("primary.example::gutenberg", self.log_text())
        self.assertNotIn("rsync.ibiblio.org", self.log_text())

    # Environment variables.
    def test_env_english_only(self):
        result = self.run_script(
            self.dest, "--catalog-file", self.catalog,
            env_extra={"GUTENBERG_ENGLISH_ONLY": "1"})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_excluded("13000/")

    def test_env_dest(self):
        result = self.run_script(env_extra={"GUTENBERG_DEST": str(self.dest)})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"{self.dest}/", self.log_text())

    # Safety checks and argument errors.
    def test_relative_dest_rejected(self):
        self.assertNotEqual(self.run_script("relative").returncode, 0)

    def test_unsafe_dest_rejected(self):
        for unsafe in ("/", "/mnt/data", "/var", "/home/someone"):
            with self.subTest(dest=unsafe):
                self.assertNotEqual(
                    self.run_script(unsafe).returncode, 0)

    def test_home_dest_rejected(self):
        self.assertNotEqual(
            self.run_script(self.root, env_extra={"HOME": str(self.root)})
            .returncode, 0)

    def test_dest_file_rejected(self):
        file_dest = self.root / "a-file"
        file_dest.write_text("x")
        self.assertNotEqual(self.run_script(file_dest).returncode, 0)

    def test_unknown_option_and_missing_value_and_extra_arg(self):
        self.assertNotEqual(self.run_script("--bogus").returncode, 0)
        self.assertNotEqual(self.run_script("--catalog-url").returncode, 0)
        self.assertNotEqual(
            self.run_script(self.dest, self.root / "other").returncode, 0)

    def test_help(self):
        result = self.run_script("--help")
        self.assertEqual(result.returncode, 0)
        self.assertIn("Usage:", result.stdout)
        self.assertIn("--english-only", result.stdout)

    def test_help_shows_env_var_defaults(self):
        result = self.run_script("--help")
        self.assertEqual(result.returncode, 0)
        for expected in (
            "GUTENBERG_DEST                    Default: /mnt/data/gutenberg",
            "GUTENBERG_HOST                    Default: gutenberg.pglaf.org",
            "GUTENBERG_FALLBACK_HOST           Default: rsync.ibiblio.org",
            "GUTENBERG_BWLIMIT                 Default: unset (unlimited)",
            "GUTENBERG_RSYNC_TIMEOUT           Default: 600",
            "GUTENBERG_ENGLISH_ONLY            Default: unset",
            "GUTENBERG_INCLUDE_MIDDLE_ENGLISH  Default: unset",
            "GUTENBERG_CATALOG_URL             Default: "
            "https://www.gutenberg.org/cache/epub/feeds/pg_catalog.csv.gz",
            "GUTENBERG_CATALOG_FILE            Default: unset",
            "GUTENBERG_UA                      Default: gutenberg-mirror/1.0 "
            "(rsync mirror; https://www.gutenberg.org/help/mirroring.html)",
        ):
            self.assertIn(expected, result.stdout)

    def test_help_shows_builtin_defaults_even_when_env_overrides_them(self):
        result = self.run_script(
            "--help",
            env_extra={
                "GUTENBERG_HOST": "example.invalid",
                "GUTENBERG_RSYNC_TIMEOUT": "42",
            })
        self.assertEqual(result.returncode, 0)
        self.assertIn("GUTENBERG_HOST                    "
                      "Default: gutenberg.pglaf.org", result.stdout)
        self.assertIn("GUTENBERG_RSYNC_TIMEOUT           Default: 600",
                      result.stdout)

    def test_lock_blocks_overlapping_run(self):
        runtime = self.root / "runtime"
        lock_fd = os.open(runtime / "gutenberg-mirror.lock",
                          os.O_RDWR | os.O_CREAT)
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            result = self.run_script(self.dest)
        finally:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
            os.close(lock_fd)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("another mirror run", result.stderr)
        self.assertFalse(self.stub_log.exists())


if __name__ == "__main__":
    unittest.main()
