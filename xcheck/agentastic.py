"""Agentastic guest Particle-1. No Auto routing, user providers or paid account."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from .types import Launch

DOCS = "https://www.agentastic.dev/docs/features/agentastic-agent"
OFFER = "https://www.agentastic.dev/api/docs/features/agentastic-agent"
MODEL = "particle-1"
WIRE = "agentastic:particle"
VERSION = "agentastic-cli 0.28.0"
# Reuse the CLI's own guest identity across runs. Never import or rotate a login.
HOME = Path.home() / ".local/state/xcheck/agentastic-guest"
FEATURES = ("hooks", "plugins", "apps", "browser_use", "in_app_browser",
            "in_app_local_automation", "external_agent_memory_import", "multi_agent_v2")


def require_offer(markdown: str) -> None:
    """The first-party Markdown export, not a cached rate or the CLI's default model.

    A changed contract is unknown: never infer zero from an alias or a headline.
    """
    heading = "### Free coding with Particle-1"
    if (not isinstance(markdown, str) or markdown.count(heading) != 1
            or not re.search(r"^\*\*Particle-1 is free\.\*\* ", markdown, re.M)):
        raise ValueError("Agentastic offer unavailable")
    body, end, _ = markdown.split(heading)[1].partition("### Particle-1 data retention and terms")
    if not end or " ".join(body.split()) != (
        "Select **Particle-1** (`agentastic:particle` or `agentastic:code-free`) by name to keep using "
        "the free coding model—1M context window, vision, 128k output, None/Low/High/Max thinking levels, "
        "and no daily request cap (including for guests). You can switch models in the same conversation "
        "with the model chip or `/model`. **Auto** can choose other models, so leave Particle-1 selected "
        "if you want to use only the free model."
    ):
        raise ValueError("Agentastic guest pricing or terms changed")


def environment(home: Path) -> dict[str, str]:
    return {"HOME": str(home), "AGENTASTIC_HOME": str(home / ".agentastic"),
            "XDG_CONFIG_HOME": str(home / ".config"), "XDG_DATA_HOME": str(home / ".local/share"),
            "XDG_CACHE_HOME": str(home / ".cache"), "XDG_STATE_HOME": str(home / ".local/state"),
            "PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "SHELL": "/bin/sh", "LANG": "C.UTF-8",
            "TERM": "dumb", "NO_COLOR": "1"}


def _read(binary: str, home: Path, *args: str) -> tuple[int, str]:
    result = subprocess.run([binary, *args], env=environment(home), cwd=home, timeout=15,
                            capture_output=True, text=True, stdin=subprocess.DEVNULL)
    return result.returncode, (result.stdout + result.stderr).strip()


def installation() -> str:
    command = shutil.which("agentastic")
    if not command:
        raise ValueError("Agentastic CLI not installed")
    binary = str(Path(command).resolve())
    # Linux builds refuse to create their helper binaries under the system
    # temporary directory. Keep the exact version check and probe a clean home.
    with tempfile.TemporaryDirectory(prefix=".xcheck-agentastic-check-", dir=Path.home()) as scratch:
        home = Path(scratch)
        (home / ".agentastic").mkdir()
        if _read(binary, home, "--version") != (0, VERSION):
            raise ValueError(f"require qualified {VERSION}")
        for args, flags in (
            (("--help",), ("--no-daemon", "--disable")),
            (("exec", "--help"), ("--json", "--cd", "--effort", "--model", "--sandbox",
                                  "--web-search", "--no-subagents", "--no-read-memories",
                                  "--ignore-user-config", "--ephemeral", "--skip-git-repo-check")),
        ):
            code, text = _read(binary, home, *args)
            if code or not set(flags).issubset(text.split()):
                raise ValueError("Agentastic CLI flag contract changed")
    return binary


def problem() -> str | None:
    try:
        binary = installation()
        if HOME.exists():
            guest_only(binary)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        return f"startup-unavailable: Agentastic guest or CLI check failed ({type(exc).__name__}; need {VERSION})"
    return None


def discover(markdown: str) -> tuple[list[dict], dict]:
    require_offer(markdown)
    ready = problem() is None
    row = {"provider": "agentastic", "model": MODEL, "name": "Particle-1 (guest)",
           "selector": f"agentastic:{MODEL}", "model_key": f"agentastic/{MODEL}",
           "equivalents": ["kilo/particle-ai/particle-1:free"],
           "source": OFFER, "pricing_source": OFFER, "provider_docs": DOCS,
           "release_date": "", "date_source": "", "client_available": ready, "tool_call": True,
           "state": "ready" if ready else "needs-client-setup", "auth_env": [],
           "access": "Guest only; Particle AI may retain and train on prompts, files and tool output"}
    return [row], {"status": "ok", "served_ids": [MODEL],
                   "rows": [{"model": MODEL, "price": "zero", "free": True, "free_access": True}]}


def guest_only(binary: str) -> None:
    HOME.mkdir(mode=0o700, parents=True, exist_ok=True)
    if HOME.is_symlink() or HOME.stat().st_uid != os.getuid() or HOME.stat().st_mode & 0o077:
        raise ValueError("unsafe guest home")
    (HOME / ".agentastic").mkdir(mode=0o700, exist_ok=True)
    code, status = _read(binary, HOME, "login", "status")
    # A fresh CLI enters guest mode on its first Particle request.
    if ((code == 1 and status == "Not logged in to Agentastic: run `agentastic login`, or set AGENTASTIC_API_KEY")
            or (code == 0 and status.startswith("Using Agentastic guest access (Code Free and Particle 1);"))):
        return
    raise ValueError("unexpected Agentastic account; guest access only")


def launch(lane, work: Path, message: Path) -> Launch:
    from . import adapters, models
    if lane.model != MODEL or lane.effort:
        raise adapters.Unavailable("model-unavailable: only agentastic:particle-1 is supported")
    try:
        require_offer(models.fetch(OFFER, as_json=False))
    except (OSError, ValueError) as exc:
        raise adapters.Unavailable("inventory-unknown: Agentastic guest price not confirmed") from exc
    try:
        binary = installation()
        guest_only(binary)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise adapters.Unavailable("startup-unavailable: Agentastic CLI or guest-only status unverified") from exc
    argv = [binary, "--no-daemon"]
    for feature in FEATURES:
        argv.extend(("--disable", feature))
    argv.extend(("exec", "--json", "--cd", str(work), "--ignore-user-config",
                 "--model", WIRE, "--effort", "max", "--ephemeral", "--skip-git-repo-check",
                 "--sandbox", "read-only", "--web-search", "disabled", "--no-subagents",
                 "--no-read-memories", "-c", 'approval_policy="never"',
                 "-c", "check_for_update_on_startup=false", "-"))
    return Launch(argv, message, env_set=environment(HOME), kind="agentastic")


def failure(message: str) -> tuple[str, dict | None]:
    """Do not copy native response bodies or account names into status or alerts."""
    if re.search(r"\b429\b|rate.?limit|too many requests", message, re.I):
        return "Agentastic rate limit (429)", {"kind": "native_error", "type": "provider.rate-limit", "status": 429}
    if re.search(r"quota|guest limit|free limit|sign up|upgrade required|payment required|\b402\b", message, re.I):
        return "Agentastic guest allowance unavailable", {"kind": "native_error", "type": "provider.quota"}
    return "Agentastic guest turn failed", None


def confirmed(thread: str | None) -> bool:
    """Exec JSONL doesn't identify the model. Require the same thread's native receipt."""
    if not thread or not re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", thread):
        return False
    path = HOME / ".agentastic/model-routing" / f"{thread}.json"
    try:
        if path.is_symlink():
            return False
        route = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return (isinstance(route, dict) and route.get("requested_model") == WIRE
            and route.get("effective_model") == WIRE and route.get("effective_provider") == "agentastic"
            and route.get("pinned") is True and route.get("fallbacks") == [])
