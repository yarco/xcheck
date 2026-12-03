"""xcheck's own Claude credential: a `claude setup-token` token in the login Keychain.

Claude lanes and the Claude meter authenticate with this one-year subscription
token, passed only to them as CLAUDE_CODE_OAUTH_TOKEN. They never read, refresh
or write Claude Code's interactive login, so its 8-hour access token, rotating
refresh token and private Keychain layout cannot block or prompt a review.
"""

from __future__ import annotations

import subprocess

SERVICE, ACCOUNT = "xcheck-claude-oauth-token", "xcheck"
SETUP = ("run `claude setup-token`, then `security add-generic-password -U -a xcheck "
         "-s xcheck-claude-oauth-token -w` and paste the token at the prompt")


class Missing(Exception):
    """No usable token: the lane is auth-required and nothing prompts."""


def read() -> str:
    try:
        p = subprocess.run(["security", "find-generic-password", "-a", ACCOUNT, "-w", "-s", SERVICE],
                           capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError) as error:
        raise OSError(f"login Keychain unreadable ({type(error).__name__})") from None
    if p.returncode == 44:  # errSecItemNotFound
        raise Missing(f"auth-required: no xcheck Claude token in the login Keychain: {SETUP}")
    if p.returncode:
        raise OSError(f"login Keychain unreadable (security exit {p.returncode}; 36 = locked: "
                      "unlock the login Keychain at the screen)")
    token = p.stdout.strip()
    if not token.startswith("sk-ant-oat") or len(token) < 40 or any(c.isspace() for c in token):
        raise Missing(f"auth-required: the xcheck Claude token item holds no `claude setup-token` token: {SETUP}")
    return token


def env() -> dict[str, str]:
    """The additions a Claude lane or meter probe makes to the scrubbed lane environment."""
    return {"CLAUDE_CODE_OAUTH_TOKEN": read(), "DISABLE_AUTOUPDATER": "1"}
