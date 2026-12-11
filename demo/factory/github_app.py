"""Dynamic per-role GitHub App installation token minter (replaces static PATs).

Instead of holding three long-lived static PATs (``aeion-build``, ``aeion-publish``,
``aeion-release``), a single GitHub App mints short-lived (1h) installation access tokens
restricted on every request to:

- one repository (``repositories: [repo]``), and
- the exact minimal permission set for the requested factory role in ``keys.CREDENTIALS``.

Zero third-party Python dependencies: signs RS256 App JWTs using ``openssl dgst -sha256 -sign``.
"""
import base64
import json
import subprocess
import time
import urllib.request
from pathlib import Path

try:
    from .keys import CREDENTIALS, CredentialError
except ImportError:
    from keys import CREDENTIALS, CredentialError


def _parse_permissions(role: str) -> dict[str, str]:
    """Derive GitHub App installation-token permissions dict directly from keys.CREDENTIALS."""
    for _cred_name, (cred_role, scopes) in CREDENTIALS.items():
        if cred_role == role and scopes:
            perms: dict[str, str] = {}
            for scope in scopes:
                key, _, level = scope.partition(":")
                if not key or level not in ("read", "write"):
                    raise CredentialError(f"invalid_scope:{scope}")
                perms[key] = level
            return perms
    raise CredentialError(f"unsupported_github_app_role:{role}")


ROLE_PERMISSIONS: dict[str, dict[str, str]] = {
    role: _parse_permissions(role) for role in ("build", "publish", "release")
}


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def mint_app_jwt(app_id: str, private_key_path: str | Path, now: int | None = None) -> str:
    """Create a short-lived RS256 JWT (9 min) authenticating the GitHub App itself."""
    if not str(app_id).strip():
        raise CredentialError("missing_github_app_id")
    pem = Path(private_key_path)
    if not pem.is_file():
        raise CredentialError(f"missing_private_key:{pem}")

    ts = int(time.time()) if now is None else int(now)
    header = _b64url(json.dumps({"alg": "RS256", "typ": "JWT"}, separators=(",", ":")).encode())
    payload = _b64url(
        json.dumps(
            {"iat": ts - 60, "exp": ts + 540, "iss": str(app_id).strip()},
            separators=(",", ":"),
        ).encode()
    )
    signing_input = f"{header}.{payload}".encode("ascii")
    proc = subprocess.run(
        ["openssl", "dgst", "-sha256", "-sign", str(pem)],
        input=signing_input,
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0 or not proc.stdout:
        raise CredentialError(f"jwt_sign_failed:{proc.stderr.decode(errors='ignore').strip()[:120]}")
    return f"{header}.{payload}.{_b64url(proc.stdout)}"


def build_token_request_body(role: str, repository: str) -> dict:
    """Build the minimal repo-scoped and role-scoped token request body (fail-closed)."""
    if role not in ROLE_PERMISSIONS:
        raise CredentialError(f"unsupported_github_app_role:{role}")
    repo_name = repository.strip().split("/")[-1]
    if not repo_name:
        raise CredentialError("missing_repository")
    return {
        "repositories": [repo_name],
        "permissions": dict(ROLE_PERMISSIONS[role]),
    }


def mint_role_token(
    role: str,
    repository: str,
    *,
    app_id: str,
    installation_id: str,
    private_key_path: str | Path,
    api_base: str = "https://api.github.com",
    opener=None,
) -> dict:
    """Mint a 1-hour ephemeral GitHub App token scoped to a single role and repository."""
    if not str(installation_id).strip():
        raise CredentialError("missing_installation_id")
    body = build_token_request_body(role, repository)
    app_jwt = mint_app_jwt(app_id, private_key_path)
    url = f"{api_base.rstrip('/')}/app/installations/{str(installation_id).strip()}/access_tokens"
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        method="POST",
        headers={
            "Authorization": f"Bearer {app_jwt}",
            "Accept": "application/vnd.github+json",
            "Content-Type": "application/json",
            "User-Agent": "aeion-factory-github-app/1.0",
        },
    )
    open_fn = opener if opener is not None else urllib.request.urlopen
    with open_fn(req, timeout=15) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    token = data.get("token", "")
    if not token:
        raise CredentialError("empty_installation_token")
    return {
        "role": role,
        "repository": body["repositories"][0],
        "permissions": data.get("permissions", body["permissions"]),
        "expires_at": data.get("expires_at", ""),
        "token": token,
    }
