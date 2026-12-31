#!/usr/bin/env python3
"""Offline tests for the Docker packaging (Dockerfile, crontab, compose).

Static checks only: the image is exercised by `docker build` / `docker run`
in Task 3's verification, not here, so no Docker daemon is needed except
for the guarded `docker compose config` test.
"""

import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOCKERFILE = ROOT / "Dockerfile"
COMPOSE_FILE = ROOT / "docker-compose.yml"
CRONTAB_FILE = ROOT / "crontab"

JOB_LINE = (
    "15 4 * * * gutenberg /usr/local/bin/mirror-gutenberg.py "
    ">> /var/log/gutenberg-mirror.log 2>&1"
)


class DockerfileTest(unittest.TestCase):
    def setUp(self):
        self.text = DOCKERFILE.read_text(encoding="utf-8")

    def test_base_image_is_debian_trixie_slim(self):
        self.assertIn("FROM debian:trixie-slim", self.text)

    def test_installs_python3_rsync_cronie_and_tini(self):
        install = self.text.split("apt-get install", 1)[1].split(
            "&&", 1)[0]
        for package in ("python3", "rsync", "cronie", "tini"):
            self.assertRegex(
                install, rf"(?m)(?:^|\s){package}(?:\s|$)",
                f"{package} should be installed via apt-get")
        # cronie replaces Debian's cron package.
        self.assertNotRegex(install, r"(?m)(?:^|\s)cron(?:\s|$)")

    def test_copies_script_and_crontab(self):
        self.assertIn("COPY mirror-gutenberg.py /usr/local/bin/",
                      self.text)
        self.assertIn("COPY crontab /etc/cron.d/gutenberg", self.text)
        self.assertIn("chmod 0644 /etc/cron.d/gutenberg", self.text)

    def test_no_entrypoint_sh(self):
        self.assertNotIn("entrypoint.sh", self.text)

    def test_creates_mirror_user_1000(self):
        self.assertRegex(self.text, r"groupadd.*--gid\s+1000")
        self.assertRegex(
            self.text, r"useradd.*--uid\s+1000.*--gid\s+1000")
        self.assertIn("--shell /usr/sbin/nologin", self.text)
        self.assertIn("1000:1000 /mnt/data/gutenberg", self.text)
        self.assertIn("/var/log/gutenberg-mirror.log", self.text)

    def test_generates_cronie_init(self):
        self.assertIn("cronie-init", self.text)
        # One-off runs: arguments exec the script as the mirror user,
        # so files it writes are owned by uid 1000 like cron jobs'.
        self.assertIn(
            'exec runuser -u gutenberg -- '
            '/usr/local/bin/mirror-gutenberg.py "$@"', self.text)
        self.assertNotIn('exec /usr/local/bin/mirror-gutenberg.py "$@"',
                         self.text)
        # Scheduled runs: fix ownership, then crond in the foreground.
        self.assertIn("chown 1000:1000 /mnt/data/gutenberg "
                      "/var/log/gutenberg-mirror.log", self.text)
        self.assertIn("exec /usr/sbin/crond -n -x load", self.text)

    def test_cronie_init_fixup_precedes_runuser_and_crond(self):
        chown = self.text.index(
            "chown 1000:1000 /mnt/data/gutenberg "
            "/var/log/gutenberg-mirror.log")
        runuser = self.text.index("exec runuser -u gutenberg --")
        crond = self.text.index("exec /usr/sbin/crond -n -x load")
        self.assertLess(chown, runuser)
        self.assertLess(runuser, crond)

    def test_entrypoint_is_tini_wrapped_cronie_init(self):
        self.assertIn(
            'ENTRYPOINT ["/usr/bin/tini", "-v", "--", '
            '"/usr/local/bin/cronie-init"]',
            self.text)
        # No unprivileged default user and no anonymous volume: crond
        # runs as root, the job runs as uid 1000.
        self.assertNotRegex(self.text, r"(?m)^USER\s")
        self.assertNotRegex(self.text, r"(?m)^VOLUME\s")

    def test_dockerignore_excludes_non_runtime_files(self):
        ignored = (ROOT / ".dockerignore").read_text(encoding="utf-8")
        self.assertIn(".git", ignored)
        self.assertIn("tests/", ignored)


class DockerComposeTest(unittest.TestCase):
    def setUp(self):
        self.text = COMPOSE_FILE.read_text(encoding="utf-8")

    def test_uses_neofob_image_and_builds_from_dockerfile(self):
        self.assertIn("image: neofob/gutenberg-mirror:latest", self.text)
        self.assertIn("build: .", self.text)

    def test_single_service_with_host_bind_mount_and_restart(self):
        self.assertIn("gutenberg-mirror:", self.text)
        self.assertIn("restart: unless-stopped", self.text)
        self.assertIn(
            '"${GUTENBERG_HOST_DEST:-/mnt/data/gutenberg}'
            ':/mnt/data/gutenberg"', self.text)

    def test_no_runtime_user_or_environment(self):
        # Schedule and GUTENBERG_* settings are baked into `crontab`.
        self.assertNotIn("environment:", self.text)
        self.assertNotRegex(self.text, r"(?m)^\s*user:")

    def test_no_obsolete_version_key(self):
        self.assertNotRegex(self.text, r"(?m)^version:")

    @unittest.skipUnless(shutil.which("docker"),
                         "docker is required for compose validation")
    def test_compose_config_validates(self):
        result = subprocess.run(
            ["docker", "compose", "-f", str(COMPOSE_FILE), "config"],
            capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("neofob/gutenberg-mirror:latest", result.stdout)
        self.assertIn("/mnt/data/gutenberg", result.stdout)


class CrontabTest(unittest.TestCase):
    def setUp(self):
        self.text = CRONTAB_FILE.read_text(encoding="utf-8")

    def test_ends_with_newline_and_sets_path(self):
        self.assertTrue(self.text.endswith("\n"))
        self.assertIn("PATH=", self.text)

    def test_daily_job_as_gutenberg(self):
        job_lines = [line for line in self.text.splitlines()
                     if line.strip() and not line.startswith("#")]
        self.assertEqual(job_lines[-1], JOB_LINE)

    def test_no_language_filtering_by_default(self):
        active = [line for line in self.text.splitlines()
                  if line.strip() and not line.startswith("#")]
        for line in active:
            self.assertNotIn("GUTENBERG_ENGLISH_ONLY", line)
            self.assertNotIn("GUTENBERG_INCLUDE_MIDDLE_ENGLISH", line)


class EntrypointRemovalTest(unittest.TestCase):
    def test_entrypoint_sh_is_gone(self):
        self.assertFalse((ROOT / "entrypoint.sh").exists())

    def test_host_crontab_directory_is_gone(self):
        self.assertFalse((ROOT / "crontab" / "gutenberg").exists())


if __name__ == "__main__":
    unittest.main()
