"""Peer environment policy, independent of launch construction and execution.

Native authentication stays canonical. A launch can restore only its deliberate
environment additions after inherited orchestrator routing and keys are removed.
XCHECK_LANE also tells the operator's shell startup to skip loading secrets.
"""
import os
from pathlib import Path

# CLAUDE* includes identity, effort, config homes and adapter routing. Keeping
# ANTHROPIC_AUTH_TOKEN/BASE_URL can silently replace subscription auth with an
# API route. ACPX_AUTH_* is promoted by acpx into the agent environment.
SCRUB_PREFIXES = ("HERDR_", "CLAUDE", "CODEX_COMPANION_", "CODEX_SANDBOX",
                  "CLINE_", "OPENCODE", "ACPX_", "CODEX_ACP_", "XCHECK_CODEX_",
                  "ANTHROPIC_", "AGENT_PROXY_", "CCR_", "VIBE_", "VIKTOR_", "AGENTASTIC_")
SCRUB_KIND = {"grok": ("GROK_",)}  # Grok rebuilds its full env; Vibe restores only its account binding
NO_HERDR = "/nonexistent/xcheck-lanes-have-no-herdr.sock"
SCRUB_NAMES = {
    "OLDPWD", "CREDENTIALS_DIRECTORY", "MAX_THINKING_TOKENS", "IS_SANDBOX",
    "CODEX_PATH", "CODEX_CONFIG", "INITIAL_AGENT_MODE", "DEFAULT_AUTH_REQUEST",
    "MODEL_PROVIDER", "APP_SERVER_LOGS", "NO_BROWSER", "CODEX_SESSION_ID", "CODEX_THREAD_ID",
    "CLOUD_ML_REGION", "GOOGLE_CLOUD_PROJECT", "GROK_SANDBOX", "GROK_HOME",
    "GROK_AUTH_PATH", "GROK_CONFIG", "GROK_CONFIG_DIR", "GROK_MANAGED_CONFIG_DIR",
    "GROK_AGENT_PROFILE", "GROK_MODEL", "GROK_REASONING_EFFORT", "GROK_TOOLS",
    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "FTP_PROXY",
    "http_proxy", "https_proxy", "all_proxy", "no_proxy", "ftp_proxy",
    "GLOBAL_AGENT_HTTP_PROXY", "GLOBAL_AGENT_HTTPS_PROXY",
    "npm_config_proxy", "npm_config_https_proxy", "grpc_proxy",
    "REQUEST_METHOD", "AGY_EGRESS_EXPLICIT", "AGY_EGRESS_SANDBOXED",
    "AGYS_REAL_HOME", "AGYS_PROFILE", "AGYS_NO_KEEPALIVE",
    "AGY_EGRESS_CONFIG_DIR", "GEMINI_HOME",
}
# Grok rebuilds its full environment; other peers retain harmless GROK_* prefs
# but not redirecting knobs that their nested shell commands could inherit.
# Region/project selectors stay out even with their paid-routing switches off.

# Strict non-secret allowlist for starting a lane runner via `/usr/bin/env -i`
# inside a Herdr pane without inheriting orchestrator routing, proxies, or keys.
RUNNER_ALLOWLIST_EXACT = frozenset({
    "PATH", "HOME", "USER", "LOGNAME", "SHELL",
    "LANG", "LC_ALL", "LC_CTYPE",
    "TERM", "COLORTERM", "TMPDIR",
    "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_RUNTIME_DIR",
    "SSL_CERT_FILE", "SSL_CERT_DIR",
})


def lane_required_provider_keys(lane) -> tuple[str, ...]:
    """Provider API-key variable names needed only by explicit env-keyed OpenCode lanes."""
    if lane is None or getattr(lane, "kind", None) != "opencode":
        return ()
    model = getattr(lane, "model", "")
    if not isinstance(model, str) or "/" not in model:
        return ()
    provider = model.split("/", 1)[0]
    if provider.startswith("zai"):
        return ("ZAI_API_KEY", "ZHIPU_API_KEY")
    if provider == "openrouter":
        return ("OPENROUTER_API_KEY",)
    if provider == "caffeine":
        return ("CAFFEINE_INFERENCE_API_KEY",)
    if provider == "kilo":
        return ("KILO_API_KEY",)
    if provider == "experiential":
        return ("EXPLABS_API_KEY",)
    return ()


def clean_runner_env(source_env: dict[str, str] | None = None) -> dict[str, str]:
    """Minimal non-secret environment for launching `xcheck lane` under `env -i`."""
    src = os.environ if source_env is None else source_env
    env: dict[str, str] = {}
    for k, v in src.items():
        if k.startswith(SCRUB_PREFIXES) or k in SCRUB_NAMES or k.endswith("_API_KEY"):
            continue
        if k in RUNNER_ALLOWLIST_EXACT or k.startswith("XCHECK_"):
            env[k] = v
    env["HERDR_SOCKET_PATH"] = NO_HERDR
    env["XCHECK_LANE"] = "1"
    return env


def scrub_runner_env(lane=None, env: dict[str, str] | None = None) -> None:
    """Scrub orchestrator routing, proxies, and unrelated API keys in place at runner startup."""
    target = os.environ if env is None else env
    keep_keys = set(lane_required_provider_keys(lane))
    prefixes = SCRUB_PREFIXES + (SCRUB_KIND.get(getattr(lane, "kind", ""), ()) if lane is not None else ())
    for k in list(target):
        if k.startswith(prefixes) or k in SCRUB_NAMES or (k.endswith("_API_KEY") and k not in keep_keys):
            target.pop(k, None)
    target["HERDR_SOCKET_PATH"] = NO_HERDR
    target["XCHECK_LANE"] = "1"


def lane_env(spec, work: Path) -> dict[str, str]:
    if spec.kind == "agentastic":
        # Do not expose other providers, logins, MCP config or a user shell to guest mode.
        return {"PWD": str(work), "HERDR_SOCKET_PATH": NO_HERDR, "XCHECK_LANE": "1", **spec.env_set}
    prefixes = SCRUB_PREFIXES + SCRUB_KIND.get(spec.kind, ())
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(prefixes) and k not in SCRUB_NAMES
           and not k.endswith("_API_KEY")}
    # OpenCode roots tools at PWD; inherited PWD would target the orchestrator.
    env["PWD"] = str(work)
    # Removing HERDR_* alone leaves the CLI's default socket reachable.
    env["HERDR_SOCKET_PATH"] = NO_HERDR
    env["XCHECK_LANE"] = "1"
    env.update(spec.env_set)
    return env
