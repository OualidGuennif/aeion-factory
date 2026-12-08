"""Unit tests for dynamic per-role GitHub App token minting (replaces static PATs)."""
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

DEMO_DIR = Path(__file__).resolve().parents[1]
if str(DEMO_DIR) not in sys.path:
    sys.path.insert(0, str(DEMO_DIR))

from factory import github_app  # noqa: E402
from factory.keys import CredentialError  # noqa: E402


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *_args):
        self.close()


class TestFactoryGitHubAppRoles(unittest.TestCase):
    def test_role_permissions_match_least_privilege_matrix(self):
        self.assertEqual(github_app.ROLE_PERMISSIONS["build"], {"contents": "read"})
        self.assertEqual(
            github_app.ROLE_PERMISSIONS["publish"],
            {"contents": "write", "pull_requests": "write"},
        )
        self.assertEqual(
            github_app.ROLE_PERMISSIONS["release"],
            {"contents": "write", "pull_requests": "write", "administration": "read"},
        )
        self.assertNotIn("inference", github_app.ROLE_PERMISSIONS)

    def test_unknown_role_or_empty_repo_fails_closed(self):
        with self.assertRaises(CredentialError):
            github_app.build_token_request_body("admin", "aeion-autonomous-forum")
        with self.assertRaises(CredentialError):
            github_app.build_token_request_body("inference", "aeion-autonomous-forum")
        with self.assertRaises(CredentialError):
            github_app.build_token_request_body("build", "   ")

    def test_build_token_request_strips_owner_prefix(self):
        body = github_app.build_token_request_body("build", "OualidGuennif/aeion-autonomous-forum")
        self.assertEqual(
            body,
            {"repositories": ["aeion-autonomous-forum"], "permissions": {"contents": "read"}},
        )

    def test_mint_role_token_sends_minimal_scoped_payload(self):
        captured = {}

        def fake_open(req, timeout=15):
            captured["url"] = req.full_url
            captured["auth"] = req.headers.get("Authorization")
            captured["body"] = json.loads(req.data.decode("utf-8"))
            return FakeResponse(
                json.dumps(
                    {
                        "token": "ghs_ephemeral_test_token",
                        "expires_at": "2026-12-08T12:00:00Z",
                        "permissions": {"contents": "write", "pull_requests": "write"},
                    }
                ).encode("utf-8")
            )

        with tempfile.NamedTemporaryFile(suffix=".pem") as pem:
            pem.write(b"dummy")
            pem.flush()
            with mock.patch.object(github_app, "mint_app_jwt", return_value="fake.jwt.token"):
                res = github_app.mint_role_token(
                    "publish",
                    "OualidGuennif/aeion-autonomous-forum",
                    app_id="12345",
                    installation_id="67890",
                    private_key_path=pem.name,
                    opener=fake_open,
                )

        self.assertEqual(captured["url"], "https://api.github.com/app/installations/67890/access_tokens")
        self.assertEqual(captured["auth"], "Bearer fake.jwt.token")
        self.assertEqual(
            captured["body"],
            {
                "repositories": ["aeion-autonomous-forum"],
                "permissions": {"contents": "write", "pull_requests": "write"},
            },
        )
        self.assertEqual(res["role"], "publish")
        self.assertEqual(res["token"], "ghs_ephemeral_test_token")
        self.assertEqual(res["repository"], "aeion-autonomous-forum")


if __name__ == "__main__":
    unittest.main()
