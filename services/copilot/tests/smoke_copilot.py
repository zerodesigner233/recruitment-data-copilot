"""copilot 冒烟测试（ST-01，unittest，不依赖 pytest）。"""
from __future__ import annotations

import os
import subprocess
import sys
import unittest
from pathlib import Path

SERVICE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = SERVICE_ROOT.parents[1]

for _p in (REPO_ROOT / "platform", SERVICE_ROOT):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))


def _py_env() -> dict[str, str]:
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join([str(REPO_ROOT / "platform"), str(SERVICE_ROOT)])
    env.setdefault("PYTHONIOENCODING", "utf-8")
    env.setdefault("PYTHONUTF8", "1")
    return env


class TestCopilotSmoke(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        from fastapi.testclient import TestClient
        from hermes_copilot.api.main import app

        cls.client = TestClient(app)

    def test_import(self) -> None:
        import hermes_copilot
        from hermes_copilot.api import main

        self.assertIsNotNone(hermes_copilot)
        self.assertTrue(hasattr(main, "app"))

    def test_healthz(self) -> None:
        resp = self.client.get("/healthz")
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body.get("status"), "ok")
        self.assertEqual(body.get("service"), "copilot")

    def test_tools_as_viewer(self) -> None:
        resp = self.client.get("/tools", headers={"X-Hermes-Role": "viewer"})
        self.assertEqual(resp.status_code, 200)
        self.assertGreater(resp.json().get("count", 0), 0)

    def test_eval_runner_cli_help(self) -> None:
        proc = subprocess.run(
            [sys.executable, "-m", "hermes_copilot.eval.runner", "--help"],
            cwd=str(SERVICE_ROOT),
            env=_py_env(),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("--cases-dir", proc.stdout)

    def test_negative_missing_role_header(self) -> None:
        resp = self.client.get("/tools")
        self.assertEqual(resp.status_code, 401)
        self.assertEqual(resp.json().get("code"), "UNAUTHENTICATED")

    def test_negative_viewer_forbidden_metrics(self) -> None:
        resp = self.client.get("/metrics", headers={"X-Hermes-Role": "viewer"})
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(resp.json().get("code"), "PERMISSION_DENIED")


if __name__ == "__main__":
    unittest.main()
