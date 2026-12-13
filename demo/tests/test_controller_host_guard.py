"""Every controller GET route refuses a non-loopback Host (DNS rebinding defense)."""
import ast
import http.client
import importlib.metadata
import json
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest

SERVER = Path(__file__).resolve().parents[1] / "app" / "server.py"
REQUIREMENTS = Path(__file__).resolve().parents[1] / "requirements.txt"


def missing_distributions():
    # Installed distributions, not import names: demo/openshell shadows the `openshell` package.
    missing = []
    for line in REQUIREMENTS.read_text().splitlines():
        name = line.split("#", 1)[0].split("==", 1)[0].strip()
        if not name:
            continue
        try:
            importlib.metadata.distribution(name)
        except importlib.metadata.PackageNotFoundError:
            missing.append(name)
    return missing


MISSING = missing_distributions()


class GuardStructureTests(unittest.TestCase):
    def test_do_get_starts_with_loopback_host_guard(self):
        tree = ast.parse(SERVER.read_text())
        handler = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "Handler")
        do_get = next(node for node in handler.body if isinstance(node, ast.FunctionDef) and node.name == "do_GET")
        guard = do_get.body[0]
        self.assertIsInstance(guard, ast.If)
        self.assertIsInstance(guard.test, ast.UnaryOp)
        self.assertIsInstance(guard.test.op, ast.Not)
        call = guard.test.operand
        self.assertIsInstance(call, ast.Call)
        self.assertEqual(getattr(call.func, "id", None), "host_origin_ok")
        respond = guard.body[0].value
        self.assertEqual(getattr(respond.func, "attr", None), "respond")
        self.assertEqual(respond.args[0].value, 403)
        self.assertEqual(ast.literal_eval(respond.args[1]), {"error": "origin_denied"})
        self.assertIsInstance(guard.body[-1], ast.Return)
        self.assertEqual(guard.orelse, [])


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@unittest.skipUnless(not MISSING, "controller requirements required (missing: %s)" % ", ".join(MISSING))
class ControllerHostGuardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = Path(tempfile.mkdtemp(prefix="aeion-host-guard-"))
        cls.addClassCleanup(shutil.rmtree, root, ignore_errors=True)
        local = root / "local"
        empty_bin = root / "bin"
        home = root / "home"
        for path in (local, empty_bin, home):
            path.mkdir()
        cls.port = free_port()
        # Built from scratch, never from os.environ: no provider keys, DOCKER_* or OPENSHELL_*.
        # PATH is an empty directory because the startup reaper (reap_idle, execute=True) runs
        # `docker` from PATH; it must never find one on a CI runner or a developer machine.
        env = {
            "PATH": str(empty_bin),
            "HOME": str(home),
            "PYTHONDONTWRITEBYTECODE": "1",
            "AEION_LOCAL_DIR": str(local),
            "AEION_DATA_DIR": str(local / "data"),
            "AEION_WORK_DIR": str(local / "work"),
            "AEION_BUDGET_LEDGER": str(local / "budget/ledger.jsonl"),
            "AEION_COCKPIT_PORT": str(cls.port),
        }
        cls.stderr = open(root / "server.stderr", "w+b")
        cls.addClassCleanup(cls.stderr.close)
        cls.process = subprocess.Popen([sys.executable, str(SERVER)], cwd=root, env=env,
                                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=cls.stderr)
        cls.addClassCleanup(cls._stop)
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            if cls.process.poll() is not None:
                break
            try:
                socket.create_connection(("127.0.0.1", cls.port), timeout=0.5).close()
                return
            except OSError:
                time.sleep(0.2)
        cls.stderr.seek(0)
        tail = cls.stderr.read()[-2000:].decode(errors="replace")
        raise RuntimeError("controller did not start (exit %s): %s" % (cls.process.poll(), tail))

    @classmethod
    def _stop(cls):
        cls.process.terminate()
        try:
            cls.process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            cls.process.kill()
            cls.process.wait(timeout=10)

    def get(self, path, host):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            connection.request("GET", path, headers={"Host": host})
            response = connection.getresponse()
            return response.status, response.read()
        finally:
            connection.close()

    def test_foreign_host_is_refused_on_runs(self):
        status, body = self.get("/api/runs", "evil.example")
        self.assertEqual(status, 403)
        self.assertEqual(json.loads(body), {"error": "origin_denied"})

    def test_loopback_hosts_are_served(self):
        for host in ("127.0.0.1:%d" % self.port, "localhost:%d" % self.port):
            with self.subTest(host=host):
                status, _ = self.get("/api/runs", host)
                self.assertEqual(status, 200)

    def test_foreign_host_is_refused_on_other_routes(self):
        for path in ("/api/health", "/api/campaigns", "/api/kpis", "/lab", "/"):
            with self.subTest(path=path):
                status, body = self.get(path, "evil.example")
                self.assertEqual(status, 403)
                self.assertEqual(json.loads(body), {"error": "origin_denied"})


if __name__ == "__main__":
    unittest.main()
