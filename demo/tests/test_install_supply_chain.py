"""install.py installs hash-locked Python dependencies and runs npm ci without lifecycle scripts."""
import importlib.util
from pathlib import Path
import re
import subprocess
import tempfile
import unittest
from unittest import mock

DEMO = Path(__file__).resolve().parents[1]
REQUIREMENTS = DEMO / "requirements.txt"
LOCK = DEMO / "requirements.lock"
INSTALL = DEMO / "install.py"


def normalize(name):
    # PEP 503 project name normalization.
    return re.sub(r"[-_.]+", "-", name).lower()


def direct_pins():
    pins = {}
    for line in REQUIREMENTS.read_text().splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            name, version = line.split("==", 1)
            pins[normalize(name)] = version.strip()
    return pins


def lock_entries():
    """Return {name: (specifier, hashes)} for each requirement in the lock, continuation lines joined."""
    entries, current = {}, None
    for raw in LOCK.read_text().splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        if raw[:1].isspace():
            if current is None:
                raise AssertionError(f"continuation line before any requirement: {raw!r}")
            current[1].extend(re.findall(r"--hash=sha256:([0-9a-f]{64})", line))
            continue
        requirement = line.rstrip("\\").split(";", 1)[0].strip()
        current = (requirement, re.findall(r"--hash=sha256:([0-9a-f]{64})", line))
        name = re.split(r"[=<>!~ \[]", requirement, maxsplit=1)[0]
        entries[normalize(name)] = current
    return entries


class LockConsistencyTests(unittest.TestCase):
    def test_every_direct_pin_is_locked_at_the_same_version(self):
        entries = lock_entries()
        for name, version in direct_pins().items():
            with self.subTest(package=name):
                self.assertIn(name, entries, "regenerate demo/requirements.lock (see demo/README.md)")
                self.assertEqual(entries[name][0].split("==", 1)[1], version,
                                 "regenerate demo/requirements.lock (see demo/README.md)")

    def test_every_locked_requirement_is_exact_and_hashed(self):
        entries = lock_entries()
        self.assertGreaterEqual(len(entries), len(direct_pins()))
        for name, (requirement, hashes) in entries.items():
            with self.subTest(package=name):
                self.assertRegex(requirement, r"^[A-Za-z0-9][A-Za-z0-9._-]*==[^=<>!~*\s]+$")
                self.assertTrue(hashes, "every locked requirement needs at least one --hash=sha256:")


class InstallCommandTests(unittest.TestCase):
    def run_install(self, existing_venv=False):
        spec = importlib.util.spec_from_file_location("demo_install_under_test", INSTALL)
        install = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(install)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        local = Path(temp.name) / ".local"
        if existing_venv:
            (local / "venv/bin").mkdir(parents=True)
            (local / "venv/bin/python").touch()
        calls = []

        def fake_run(argv, **kwargs):
            calls.append((list(argv), kwargs))
            return subprocess.CompletedProcess(argv, 0)

        with mock.patch.object(install, "LOCAL", local), \
                mock.patch.object(install, "VENV", local / "venv"), \
                mock.patch.object(install.shutil, "which", side_effect=lambda tool: f"/usr/bin/{tool}"), \
                mock.patch.object(install.subprocess, "check_output", return_value=b"v24.21.0\n") as version, \
                mock.patch.object(install.subprocess, "run", side_effect=fake_run), \
                mock.patch("builtins.print"):
            install.main()
        version.assert_called_once_with(["/usr/bin/node", "--version"])
        return install, local, calls

    def test_commands_use_the_hashed_lock_and_skip_npm_scripts(self):
        install, local, calls = self.run_install()
        python = str(local / "venv/bin/python")
        self.assertEqual([argv for argv, _ in calls], [
            [install.sys.executable, "-m", "venv", "--clear", str(local / "venv")],
            [python, "-m", "pip", "install", "--quiet", "--require-hashes", "-r", str(DEMO / "requirements.lock")],
            [python, str(DEMO / "fetch_tokenizers.py")],
            ["npm", "ci", "--ignore-scripts", "--no-audit", "--no-fund"],
        ])
        self.assertEqual(calls[-1][1], {"cwd": DEMO / "flue", "check": True})
        self.assertTrue(all(kwargs.get("check") is True for _, kwargs in calls))
        self.assertFalse(any(str(REQUIREMENTS) in argv for argv, _ in calls))
        self.assertFalse(any(argv[:2] == ["npm", "rebuild"] for argv, _ in calls))
        self.assertTrue((local / "work/published").is_dir())

    def test_an_existing_venv_is_cleared_before_the_hashed_install(self):
        # pip --require-hashes skips already-satisfied packages, so a reused venv would go unverified.
        install, local, calls = self.run_install(existing_venv=True)
        self.assertEqual(calls[0][0], [install.sys.executable, "-m", "venv", "--clear", str(local / "venv")])
        self.assertIn("--require-hashes", calls[1][0])


if __name__ == "__main__":
    unittest.main()
