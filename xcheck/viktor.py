"""Optional Viktor MCP lane: OAuth custody, zero-credit admission, packet packaging and runner.

Viktor (https://api.viktor.com/mcp) runs in a hosted cloud sandbox and cannot
read local `/tmp/agent-offload/...` paths. It exposes Streamable HTTP MCP tools
over Claude Code's OAuth 2.1 + PKCE Keychain session (`Claude Code-credentials`
-> `mcpOAuth`), with `speed: "smarter" | "faster"` routing to the workspace's
default model or `!fast` override configured at app.viktor.com.

Authentication stays in Claude Code's Keychain item (read-only from xcheck).
When the short-lived access token expires or nears expiry, xcheck invokes a
bounded, serialized `claude mcp get viktor` so Claude Code itself refreshes its
own Keychain entry without hand-rolling OAuth or risking refresh-token rotation
drift. Nothing here prints or logs OAuth tokens, logs out Claude Code, or
enables API-key billing.
"""
from __future__ import annotations

import fcntl
import hashlib
import http.client
import json
import math
import os
import re
import shutil
import signal
import ssl
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

from . import files
from .environment import lane_env
from .files import atomic_write, defer_stop, end_group, now
from .types import Lane, Launch

MCP_URL = "https://api.viktor.com/mcp"
SPEEDS = ("smarter", "faster")
MAX_MESSAGE_CHARS = 100_000
MAX_JSON_BODY_BYTES = 16 * 1024 * 1024
KEYCHAIN_CMD = ["security", "find-generic-password", "-w", "-s", "Claude Code-credentials"]
CLAUDE_BIN: str | None = None
USER_AGENT = "xcheck-viktor/1"

TOKEN_EXPIRY_MARGIN = 60.0
REFRESH_TIMEOUT = 45.0
ADMISSION_TIMEOUT = 150.0
HTTP_CONNECT_TIMEOUT = 30.0
HTTP_READ_TIMEOUT = 90.0
WAIT_CHUNK_SECONDS = 120
POLL_FALLBACK_INTERVAL = 5.0
CANCEL_TIMEOUT = 8.0
MAX_TRANSIENT_WAIT_ERRORS = 3

NON_TERMINAL_STATUSES = frozenset({"queued", "in_progress", "pending", "running"})
TERMINAL_ERROR_STATUSES = frozenset({"failed", "cancelled", "timed_out", "requires_action"})

DELIVERY_REMINDER = (
    "Viktor delivery reminder: put the complete review verbatim (all required headings, "
    "the PROOF line, and RESULT_COMPLETE or RESULT_INVALID) directly in the markdown body "
    "of your Viktor final response/result tool call. That call ends the run immediately "
    "with no post-tool assistant message; never pass a placeholder like 'See final message' "
    "or deliver only an artifact file, even if PROMPT.md says 'after all tools'."
)

BIN = Path(__file__).resolve().parent.parent / "bin" / "xcheck"

_SECRET_RE = re.compile(
    r"(?:Bearer\s+[A-Za-z0-9._~+/=-]{8,}|zt_live_sk_[A-Za-z0-9_-]+|eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+)",
    re.IGNORECASE,
)


class ViktorError(Exception):
    pass


class AuthError(ViktorError):
    def __init__(self, message: str, *, http_status: int | None = None):
        super().__init__(message)
        self.http_status = http_status


class TransportError(ViktorError):
    def __init__(self, message: str, *, http_status: int | None = None,
                 retryable: bool = False, retry_after: float | None = None):
        super().__init__(message)
        self.http_status = http_status
        self.retryable = retryable
        self.retry_after = retry_after


class ToolError(ViktorError):
    def __init__(self, message: str, *, code: str = "", http_status: int | None = None):
        super().__init__(message)
        self.code = code
        self.http_status = http_status


class PayloadTooLarge(ViktorError):
    def __init__(self, length: int, limit: int = MAX_MESSAGE_CHARS):
        super().__init__(
            f"startup-unavailable: packaged packet is {length:,} chars, exceeding Viktor MCP's "
            f"{limit:,}-char message limit; trim evidence/ or omit Viktor for this run"
        )
        self.length = length
        self.limit = limit


class _Cancelled(BaseException):
    def __init__(self, signum: int):
        super().__init__(signal.Signals(signum).name)
        self.signum = signum


def scrub(text: str, limit: int = 240) -> str:
    """Collapse whitespace, strip tokens/secrets and clip for safe diagnostics."""
    cleaned = _SECRET_RE.sub("[redacted]", str(text or ""))
    cleaned = re.sub(r"[\x00-\x1f\x7f]+", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned if len(cleaned) <= limit else cleaned[: limit - 1] + "…"


# ------------------------------------------------------------------ OAuth custody


def _norm_url(url: str) -> str:
    return url.strip().rstrip("/")


def _find_viktor_entry(payload: dict, expected_url: str | None = None) -> dict | None:
    mcp_oauth = payload.get("mcpOAuth")
    if not isinstance(mcp_oauth, dict):
        return None
    want = _norm_url(expected_url or MCP_URL)
    exact: dict | None = None
    by_name: dict | None = None
    for entry in mcp_oauth.values():
        if not isinstance(entry, dict):
            continue
        url = entry.get("serverUrl")
        name = entry.get("serverName")
        if isinstance(url, str) and _norm_url(url) == want:
            exact = entry
            break
        if name == "viktor" and (url is None or (isinstance(url, str) and _norm_url(url) == want)):
            by_name = entry
    return exact or by_name


def read_oauth_entry(*, expected_url: str | None = None) -> dict:
    """Read Claude Code's Viktor mcpOAuth entry from Keychain (read-only)."""
    try:
        proc = subprocess.run(KEYCHAIN_CMD, capture_output=True, text=True, timeout=10,
                              stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        raise AuthError("auth-required: reading Claude Code credentials from Keychain timed out") from None
    except OSError as exc:
        raise AuthError(f"auth-required: Keychain lookup unavailable ({type(exc).__name__})") from None
    if proc.returncode == 44:
        raise AuthError("auth-required: no Claude Code credentials in the Keychain; "
                        "connect Viktor with `claude mcp login viktor`")
    if proc.returncode == 36:
        raise AuthError("auth-required: the login keychain is locked; unlock it interactively at the screen")
    if proc.returncode != 0:
        raise AuthError(f"auth-required: Keychain unreadable (security exit {proc.returncode})")
    try:
        data = json.loads(proc.stdout)
    except ValueError:
        raise AuthError("auth-required: Claude Code Keychain credentials are not valid JSON") from None
    if not isinstance(data, dict):
        raise AuthError("auth-required: Claude Code Keychain credentials have unexpected shape")
    entry = _find_viktor_entry(data, expected_url=expected_url)
    if entry is None:
        raise AuthError("auth-required: no Viktor OAuth credential in Claude Code Keychain; "
                        "run `claude mcp login viktor`")
    access = entry.get("accessToken")
    refresh = entry.get("refreshToken")
    has_access = isinstance(access, str) and bool(access.strip())
    has_refresh = isinstance(refresh, str) and bool(refresh.strip())
    if not (has_access or has_refresh):
        raise AuthError("auth-required: Viktor OAuth entry holds no usable token; "
                        "run `claude mcp login viktor`")
    return entry


def is_token_fresh(entry: dict, *, now_s: float | None = None, margin: float = TOKEN_EXPIRY_MARGIN) -> bool:
    """True when entry holds a non-empty accessToken not expiring within `margin` seconds."""
    token = entry.get("accessToken")
    if not isinstance(token, str) or not token.strip():
        return False
    if "expiresAt" in entry and entry["expiresAt"] is not None:
        exp = entry["expiresAt"]
        if isinstance(exp, bool) or not isinstance(exp, (int, float)) or not math.isfinite(exp) or exp <= 0:
            return False
        current = time.time() if now_s is None else now_s
        return exp > (current + margin) * 1000.0
    return True


def refresh_oauth_native(*, timeout: float = REFRESH_TIMEOUT) -> None:
    """Let Claude Code refresh its own Viktor OAuth token in Keychain (zero credits).

    `claude mcp get viktor` refreshes an expired access token before probing the
    endpoint, so the Keychain item is updated even if Claude's short MCP probe
    later times out. Callers re-read Keychain to verify freshness.
    """
    claude = CLAUDE_BIN or shutil.which("claude")
    if not claude:
        raise AuthError("auth-required: Viktor OAuth token expired and `claude` is not on PATH "
                        "to refresh it; run `claude mcp login viktor`")
    env = lane_env(Launch([], None, env_set={"DISABLE_AUTOUPDATER": "1"}), Path.cwd())
    proc = None
    try:
        proc = subprocess.Popen(
            [claude, "mcp", "get", "viktor"], env=env, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        try:
            proc.wait(timeout=max(1.0, timeout))
        except subprocess.TimeoutExpired:
            # Even a timeout after token refresh may have updated Keychain; caller verifies.
            pass
    except OSError:
        pass
    finally:
        if proc is not None:
            if proc.poll() is None:
                end_group(proc.pid)
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass


def _auth_lock_path() -> Path:
    path = files.ROOT / ".pools" / "viktor" / "auth"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def get_token(*, allow_refresh: bool = True, force_refresh: bool = False,
              previous_token: str | None = None, deadline: float | None = None,
              expected_url: str | None = None, margin: float = TOKEN_EXPIRY_MARGIN) -> str:
    """Return a usable Viktor OAuth access token without hand-rolling OAuth."""
    entry = read_oauth_entry(expected_url=expected_url)
    if not force_refresh and is_token_fresh(entry, margin=margin):
        return entry["accessToken"].strip()
    if not allow_refresh:
        raise AuthError("auth-required: Viktor OAuth token expired or near expiry; "
                        "run `claude mcp get viktor` or `claude mcp login viktor`")
    with open(_auth_lock_path(), "a+") as lock:
        while True:
            if deadline is not None and time.monotonic() >= deadline:
                raise AuthError("auth-required: timed out waiting for Viktor OAuth refresh lock")
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                time.sleep(0.1)
        entry = read_oauth_entry(expected_url=expected_url)
        if not force_refresh and is_token_fresh(entry, margin=margin):
            return entry["accessToken"].strip()
        if (force_refresh and previous_token and is_token_fresh(entry, margin=margin)
                and entry["accessToken"].strip() != previous_token):
            return entry["accessToken"].strip()
        budget = REFRESH_TIMEOUT
        if deadline is not None:
            left = deadline - time.monotonic()
            if left <= 0:
                raise AuthError("auth-required: timed out before Viktor OAuth refresh")
            budget = min(budget, left)
        refresh_oauth_native(timeout=budget)
        entry = read_oauth_entry(expected_url=expected_url)
        if not is_token_fresh(entry, margin=margin):
            raise AuthError("auth-required: Viktor OAuth token could not be refreshed; "
                            "run `claude mcp login viktor`")
        token = entry["accessToken"].strip()
        if force_refresh and previous_token and token == previous_token:
            raise AuthError("auth-required: Viktor rejected the current OAuth token and refresh "
                            "did not issue a new one; run `claude mcp login viktor`")
        return token


def problem(lane: Lane | None = None, *, expected_url: str | None = None) -> str | None:
    """Zero-network, zero-credit preflight check before pool admission."""
    if lane is not None and lane.model not in SPEEDS:
        return f"startup-unavailable: viktor selector must be viktor:smarter or viktor:faster (got {lane.model!r})"
    try:
        read_oauth_entry(expected_url=expected_url)
    except AuthError as exc:
        return str(exc)
    return None


# ------------------------------------------------------------------ Streamable HTTP MCP


def _parse_retry_after(raw: str | None) -> float | None:
    if not raw:
        return None
    try:
        val = float(raw)
        return val if math.isfinite(val) and val > 0 else None
    except ValueError:
        return None


def _unwrap_tool_result(rpc: dict) -> dict:
    """Extract structured JSON payload from an MCP JSON-RPC tools/call response."""
    if not isinstance(rpc, dict):
        raise TransportError("Viktor MCP returned non-object JSON-RPC message")
    if isinstance(rpc.get("error"), dict):
        err = rpc["error"]
        msg = scrub(err.get("message") or str(err))
        code = str(err.get("code") or "")
        raise ToolError(f"Viktor MCP RPC error ({code}): {msg}" if code else f"Viktor MCP RPC error: {msg}",
                        code=code)
    result = rpc.get("result")
    if not isinstance(result, dict):
        raise TransportError("Viktor MCP JSON-RPC response missing result object")
    data: dict | None = None
    if isinstance(result.get("structuredContent"), dict):
        data = result["structuredContent"]
    else:
        chunks = [c.get("text", "") for c in (result.get("content") or [])
                  if isinstance(c, dict) and c.get("type") == "text" and isinstance(c.get("text"), str)]
        joined = "\n".join(chunks).strip()
        if joined:
            try:
                parsed = json.loads(joined)
                data = parsed if isinstance(parsed, dict) else {"text": joined}
            except ValueError:
                data = {"text": joined}
        else:
            data = {}
    if result.get("isError"):
        code = ""
        http_status = None
        if isinstance(data.get("error"), str):
            code = data["error"]
        elif isinstance(data.get("error"), dict) and isinstance(data["error"].get("code"), str):
            code = data["error"]["code"]
        if isinstance(data.get("http_status"), int):
            http_status = data["http_status"]
        msg = data.get("message") or data.get("detail") or data.get("text") or json.dumps(data)
        detail = scrub(str(msg))
        label = f"{code}: {detail}" if code and code not in detail else (detail or code or "tool error")
        raise ToolError(label, code=code, http_status=http_status)
    return data


def _read_sse_response(resp: http.client.HTTPResponse, conn: http.client.HTTPConnection,
                       req_id: int, read_timeout: float, deadline: float | None,
                       on_heartbeat, on_progress) -> dict:
    """Read Streamable HTTP `text/event-stream` lines until our JSON-RPC reply arrives."""
    data_lines: list[str] = []

    def dispatch() -> dict | None:
        if not data_lines:
            return None
        raw = "\n".join(data_lines)
        data_lines.clear()
        try:
            msg = json.loads(raw)
        except ValueError:
            return None
        if not isinstance(msg, dict):
            return None
        if msg.get("id") == req_id and ("result" in msg or "error" in msg):
            return msg
        if msg.get("method") == "notifications/progress" and on_progress is not None:
            on_progress(msg.get("params") if isinstance(msg.get("params"), dict) else {})
        return None

    while True:
        step_timeout = read_timeout
        if deadline is not None:
            left = deadline - time.monotonic()
            if left <= 0:
                raise TransportError("Viktor MCP stream timed out", retryable=True)
            step_timeout = min(step_timeout, max(0.2, left))
        if conn.sock is not None:
            conn.sock.settimeout(step_timeout)
        raw_line = resp.readline(MAX_JSON_BODY_BYTES)
        if not raw_line:
            found = dispatch()
            if found is not None:
                return found
            raise TransportError("Viktor MCP stream closed without a JSON-RPC reply", retryable=True)
        line = raw_line.decode("utf-8", errors="replace").rstrip("\r\n")
        if line.startswith(":"):
            if on_heartbeat is not None:
                on_heartbeat()
            continue
        if line == "":
            found = dispatch()
            if found is not None:
                return found
            continue
        if line.startswith("data:"):
            val = line[5:]
            if val.startswith(" "):
                val = val[1:]
            data_lines.append(val)


def mcp_call(tool_name: str, arguments: dict, token: str, *, url: str | None = None,
             req_id: int = 1, connect_timeout: float = HTTP_CONNECT_TIMEOUT,
             read_timeout: float = HTTP_READ_TIMEOUT, deadline: float | None = None,
             on_heartbeat=None, on_progress=None) -> dict:
    """Perform one authenticated Streamable HTTP MCP `tools/call` (no proxies)."""
    target = url or MCP_URL
    parsed = urlsplit(target)
    if parsed.scheme not in ("https", "http") or not parsed.hostname:
        raise TransportError(f"invalid Viktor MCP URL scheme: {parsed.scheme!r}")
    path = parsed.path or "/"
    if parsed.query:
        path = f"{path}?{parsed.query}"
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    params: dict = {"name": tool_name, "arguments": arguments}
    if on_progress is not None:
        params["_meta"] = {"progressToken": f"xcheck-{req_id}"}
    body = json.dumps({
        "jsonrpc": "2.0",
        "id": req_id,
        "method": "tools/call",
        "params": params,
    }).encode("utf-8")
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        "User-Agent": USER_AGENT,
    }
    first_timeout = connect_timeout
    if deadline is not None:
        left = deadline - time.monotonic()
        if left <= 0:
            raise TransportError("Viktor MCP request deadline expired", retryable=True)
        first_timeout = min(first_timeout, max(0.2, left))
    if parsed.scheme == "https":
        conn: http.client.HTTPConnection = http.client.HTTPSConnection(
            parsed.hostname, port, timeout=first_timeout, context=ssl.create_default_context())
    else:
        conn = http.client.HTTPConnection(parsed.hostname, port, timeout=first_timeout)
    try:
        conn.request("POST", path, body=body, headers=headers)
        if conn.sock is not None:
            wait_hdr = read_timeout
            if deadline is not None:
                left = deadline - time.monotonic()
                if left <= 0:
                    raise TransportError("Viktor MCP response header timed out", retryable=True)
                wait_hdr = min(wait_hdr, max(0.2, left))
            conn.sock.settimeout(wait_hdr)
        resp = conn.getresponse()
        if resp.status in (401, 403):
            resp.read(4096)
            raise AuthError(f"auth-required: Viktor MCP returned HTTP {resp.status}", http_status=resp.status)
        if resp.status == 429:
            err_body = resp.read(8192).decode("utf-8", errors="replace")
            retry_after = _parse_retry_after(resp.getheader("Retry-After"))
            raise TransportError(f"Viktor MCP rate limited (HTTP 429): {scrub(err_body, 180)}",
                                 http_status=429, retryable=True, retry_after=retry_after)
        if resp.status < 200 or resp.status >= 300:
            err_body = resp.read(8192).decode("utf-8", errors="replace")
            raise TransportError(f"Viktor MCP HTTP {resp.status}: {scrub(err_body, 180)}",
                                 http_status=resp.status, retryable=resp.status >= 500)
        ctype = (resp.getheader("Content-Type") or "").split(";", 1)[0].strip().lower()
        if ctype == "text/event-stream":
            rpc = _read_sse_response(resp, conn, req_id, read_timeout, deadline, on_heartbeat, on_progress)
        elif ctype == "application/json":
            raw = resp.read(MAX_JSON_BODY_BYTES + 1)
            if len(raw) > MAX_JSON_BODY_BYTES:
                raise TransportError("Viktor MCP JSON response exceeded size bound")
            try:
                rpc = json.loads(raw.decode("utf-8", errors="replace"))
            except ValueError as exc:
                raise TransportError(f"Viktor MCP returned invalid JSON ({exc})") from None
        else:
            raise TransportError(f"Viktor MCP returned unexpected Content-Type {ctype!r}")
    except (TimeoutError, OSError, http.client.HTTPException) as exc:
        raise TransportError(f"Viktor MCP transport error ({type(exc).__name__}): {scrub(str(exc), 160)}",
                             retryable=True) from None
    finally:
        conn.close()
    return _unwrap_tool_result(rpc)


def authed_call(tool_name: str, arguments: dict, *, url: str | None = None, req_id: int = 1,
                connect_timeout: float = HTTP_CONNECT_TIMEOUT, read_timeout: float = HTTP_READ_TIMEOUT,
                deadline: float | None = None, allow_refresh: bool = True,
                margin: float = TOKEN_EXPIRY_MARGIN,
                on_heartbeat=None, on_progress=None) -> dict:
    """Execute an authenticated MCP tool call, refreshing once on HTTP 401."""
    token = get_token(allow_refresh=allow_refresh, deadline=deadline, expected_url=url, margin=margin)
    try:
        return mcp_call(tool_name, arguments, token, url=url, req_id=req_id,
                        connect_timeout=connect_timeout, read_timeout=read_timeout,
                        deadline=deadline, on_heartbeat=on_heartbeat, on_progress=on_progress)
    except AuthError as exc:
        if exc.http_status != 401 or not allow_refresh:
            raise
        token = get_token(allow_refresh=True, force_refresh=True, previous_token=token,
                          deadline=deadline, expected_url=url, margin=margin)
        return mcp_call(tool_name, arguments, token, url=url, req_id=req_id + 1000,
                        connect_timeout=connect_timeout, read_timeout=read_timeout,
                        deadline=deadline, on_heartbeat=on_heartbeat, on_progress=on_progress)


# ------------------------------------------------------------------ Zero-credit admission


def admission(lane: Lane, *, timeout: float = ADMISSION_TIMEOUT, url: str | None = None) -> str | None:
    """Zero-credit live health check via `list_threads(limit=1)`. None when admitted."""
    if blocked := problem(lane, expected_url=url):
        return blocked
    deadline = time.monotonic() + max(1.0, timeout)
    last_err: Exception | None = None
    for attempt in range(2):
        if time.monotonic() >= deadline:
            break
        try:
            data = authed_call(
                "list_threads", {"limit": 1}, url=url, req_id=10 + attempt,
                connect_timeout=min(HTTP_CONNECT_TIMEOUT, max(1.0, deadline - time.monotonic())),
                read_timeout=min(HTTP_READ_TIMEOUT, max(1.0, deadline - time.monotonic())),
                deadline=deadline, allow_refresh=True,
            )
            if not isinstance(data, dict) or not isinstance(data.get("threads"), list):
                return "startup-unavailable: Viktor MCP list_threads returned an unexpected shape"
            return None
        except AuthError as exc:
            return str(exc)
        except (TransportError, ToolError) as exc:
            last_err = exc
            retryable = isinstance(exc, TransportError) and exc.retryable
            if attempt == 0 and retryable and (deadline - time.monotonic()) > 10.0:
                time.sleep(min(2.0, max(0.1, deadline - time.monotonic() - 5.0)))
                continue
            break
    detail = scrub(str(last_err)) if last_err else "health check timed out"
    return f"startup-unavailable: Viktor MCP health check failed ({detail})"


# ------------------------------------------------------------------ Packet packaging


def _safe_fence(text: str) -> str:
    longest = max((len(m.group(0)) for m in re.finditer(r"`+", text)), default=0)
    return "`" * max(4, longest + 1)


def _proof_target_from_packet(packet_text: str) -> str | None:
    for line in packet_text.splitlines():
        m = re.match(r"^Proof target:\s*(\S+)\s*$", line)
        if m:
            return m.group(1)
    return None


def package_packet(work: Path, preamble: str | None = None, *,
                   web: bool = True, blind: bool = True,
                   max_chars: int = MAX_MESSAGE_CHARS,
                   order_seed: str | None = None) -> str:
    """Package the immutable staged workspace into a single Viktor message.

    Preserves PACKET.md, PROMPT.md and all evidence/ files verbatim with exact
    relative paths. When `order_seed` is provided (e.g. a deterministic per-lane
    blind seed), deterministically permutes non-proof-target `evidence/` files to
    mitigate document-order position bias without mutating `.packet/`. Orders the
    proof target last inside the staged block and appends `DELIVERY_REMINDER`
    after it so `PROMPT.md`'s local-CLI "after all tools" wording cannot trick
    Viktor into submitting a stub. When `preamble` is omitted, uses
    `run._message(web, "viktor", blind=blind)` so preflight size checks match
    the actual Viktor runtime preamble. Fails closed on symlinks, non-UTF-8
    files, or payloads exceeding Viktor's 100k-char limit.
    """
    if preamble is None:
        from . import run as run_mod
        preamble = run_mod._message(web, "viktor", blind=blind)
    packet_path = work / "PACKET.md"
    prompt_path = work / "PROMPT.md"
    for req in (packet_path, prompt_path):
        if req.is_symlink() or not req.is_file():
            raise ValueError(f"missing staged file: {req.name}")
    try:
        packet_text = packet_path.read_text(encoding="utf-8")
        prompt_text = prompt_path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(f"staged packet file is not UTF-8: {exc}") from None

    evidence_files: list[tuple[str, str]] = []
    evidence_dir = work / "evidence"
    if evidence_dir.exists():
        if evidence_dir.is_symlink() or not evidence_dir.is_dir():
            raise ValueError("staged evidence must be a real directory")
        paths = sorted((p for p in evidence_dir.rglob("*") if not p.is_dir()),
                       key=lambda p: p.relative_to(work).as_posix())
        for path in paths:
            rel = path.relative_to(work).as_posix()
            if path.is_symlink():
                raise ValueError(f"staged files must not be symlinks: {rel}")
            if not path.is_file():
                continue
            try:
                content = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                raise ValueError(
                    f"Viktor cloud lane cannot package non-UTF-8 file {rel}; "
                    "remove binary files from evidence/ or omit Viktor for this run"
                ) from None
            evidence_files.append((rel, content))

    proof_target = _proof_target_from_packet(packet_text)
    if proof_target:
        # Preserve the "proof target staged last" invariant in the packaged stream.
        rest = [item for item in evidence_files if item[0] != proof_target]
        tail = [item for item in evidence_files if item[0] == proof_target]
    else:
        rest = list(evidence_files)
        tail = []
    if order_seed:
        rest.sort(key=lambda item: hashlib.sha256(f"{order_seed}\0{item[0]}".encode("utf-8")).hexdigest())
    evidence_files = [*rest, *tail]

    all_files = [("PACKET.md", packet_text), ("PROMPT.md", prompt_text), *evidence_files]
    parts = [
        preamble.rstrip(),
        "",
        "--- STAGED PACKET FILES (immutable snapshot; exact relative paths preserved) ---",
        f"Manifest ({len(all_files)} files):",
        *(f"- {rel}" for rel, _ in all_files),
        "",
    ]
    for rel, content in all_files:
        fence = _safe_fence(content)
        body = content[:-1] if content.endswith("\n") else content
        parts.extend([f"=== FILE: {rel} ===", fence, body, fence, ""])
    parts.append("--- END OF STAGED PACKET FILES ---")
    parts.append("")
    parts.append(DELIVERY_REMINDER)
    packaged = "\n".join(parts) + "\n"
    if len(packaged) > max_chars:
        raise PayloadTooLarge(len(packaged), max_chars)
    return packaged


def launch(lane: Lane, work: Path, message: Path, log: Path, web: bool, *,
           order_seed: str | None = None) -> Launch:
    """Build the subprocess launch spec for a Viktor lane after packet staging."""
    from .adapters import Unavailable
    if lane.model not in SPEEDS:
        raise Unavailable(f"startup-unavailable: invalid viktor selector {lane.model!r}; use smarter or faster")
    try:
        preamble = message.read_text(encoding="utf-8")
        packaged = package_packet(work, preamble, order_seed=order_seed)
    except PayloadTooLarge as exc:
        raise Unavailable(str(exc)) from None
    except (OSError, ValueError) as exc:
        raise Unavailable(f"startup-unavailable: could not package packet for Viktor ({scrub(str(exc), 200)})") from None
    payload_path = log.parent / "viktor-payload.txt"
    atomic_write(payload_path, packaged)
    digest = hashlib.sha256(f"{log.parent.resolve()}\0{lane.name}\0{lane.model}".encode("utf-8")).hexdigest()[:32]
    idem_key = f"xcheck-{lane.name}-{digest}"
    argv = [
        sys.executable, "-I", str(BIN), "viktor-exec",
        "--speed", lane.model,
        "--payload", str(payload_path),
        "--idempotency-key", idem_key,
        "--log", str(log),
    ]
    return Launch(argv, None, env_set={"XCHECK_ROOT": str(files.ROOT)}, kind="viktor")


# ------------------------------------------------------------------ Subprocess runner


def _extract_ids(data: dict) -> tuple[str | None, str | None]:
    thread = data.get("thread") if isinstance(data.get("thread"), dict) else {}
    run_obj = data.get("run") if isinstance(data.get("run"), dict) else {}
    thread_id = data.get("thread_id") or thread.get("id")
    run_id = data.get("run_id") or run_obj.get("id")
    return (thread_id if isinstance(thread_id, str) and thread_id else None,
            run_id if isinstance(run_id, str) and run_id else None)


def _extract_status(data: dict) -> str:
    run_obj = data.get("run") if isinstance(data.get("run"), dict) else {}
    raw = data.get("status") or run_obj.get("status")
    return raw.strip().lower() if isinstance(raw, str) and raw.strip() else ""


def _extract_markdown(data: dict) -> tuple[str, list[str]]:
    """Extract final markdown answer text and safe artifact filenames from a run result."""
    run_obj = data.get("run") if isinstance(data.get("run"), dict) else {}
    run_result = run_obj.get("result") if isinstance(run_obj.get("result"), dict) else {}
    result = data.get("result") if isinstance(data.get("result"), dict) else {}
    text = ""
    for container in (result, run_result, data, run_obj):
        for key in ("markdown", "text", "output"):
            val = container.get(key)
            if isinstance(val, str) and val.strip():
                text = val
                break
        if text:
            break
    artifacts: list[str] = []
    for container in (result, run_result, data, run_obj):
        raw_artifacts = container.get("artifacts")
        if isinstance(raw_artifacts, list) and raw_artifacts:
            for item in raw_artifacts[:10]:
                if isinstance(item, dict):
                    name = item.get("filename") or item.get("name") or item.get("path") or item.get("id")
                    if isinstance(name, str) and name.strip():
                        artifacts.append(scrub(name, 80))
            break
    return text, artifacts


def _extract_run_error(data: dict, status: str) -> str:
    run_obj = data.get("run") if isinstance(data.get("run"), dict) else {}
    for container in (data, run_obj):
        err = container.get("error")
        if isinstance(err, dict):
            msg = err.get("message") or err.get("code") or json.dumps(err)
            return scrub(f"Viktor run {status}: {msg}")
        if isinstance(err, str) and err.strip():
            return scrub(f"Viktor run {status}: {err}")
        for key in ("failure_reason", "reason", "message"):
            val = container.get(key)
            if isinstance(val, str) and val.strip():
                return scrub(f"Viktor run {status}: {val}")
    return f"Viktor run ended with status {status or 'unknown'}"


def _emit(event: dict) -> None:
    print(json.dumps(event, ensure_ascii=False), flush=True)


def _log(path: Path, message: str) -> None:
    try:
        with path.open("a", encoding="utf-8") as fh:
            fh.write(f"[{now()}] {scrub(message, 400)}\n")
    except OSError:
        pass


def exec_lane(speed: str, payload_path: Path, idempotency_key: str, log_path: Path, *,
              url: str | None = None, wait_chunk_seconds: int = WAIT_CHUNK_SECONDS,
              poll_interval: float = POLL_FALLBACK_INTERVAL) -> int:
    """Execute one Viktor review turn: create_thread -> wait_for_run -> get_run_result.

    Emits structured `viktor.*` JSONL events on stdout for `adapters.Reader`,
    `view.Pane`, and `activity.Activity`. On SIGTERM/SIGINT/SIGHUP, issues a
    bounded `cancel_run` against Viktor's cloud run before exiting.
    """
    def _on_signal(signum, _frame):
        raise _Cancelled(signum)

    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, _on_signal)

    run_id: str | None = None
    thread_id: str | None = None
    terminal = False
    req_seq = 1

    def next_id() -> int:
        nonlocal req_seq
        req_seq += 1
        return req_seq

    try:
        if speed not in SPEEDS:
            raise ViktorError(f"invalid viktor speed {speed!r}")
        payload = payload_path.read_text(encoding="utf-8")
        if len(payload) > MAX_MESSAGE_CHARS:
            raise PayloadTooLarge(len(payload), MAX_MESSAGE_CHARS)

        _log(log_path, f"starting Viktor create_thread speed={speed} chars={len(payload)}")
        created = authed_call(
            "create_thread",
            {
                "message": payload,
                "speed": speed,
                "idempotency_key": idempotency_key,
                "metadata": {"source": "xcheck", "speed": speed},
            },
            url=url,
            req_id=next_id(),
            connect_timeout=HTTP_CONNECT_TIMEOUT,
            read_timeout=HTTP_READ_TIMEOUT,
            on_heartbeat=lambda: _emit({"type": "viktor.heartbeat", "phase": "create_thread"}),
        )
        thread_id, run_id = _extract_ids(created)
        if not run_id:
            raise ViktorError("Viktor create_thread returned no run_id")
        _log(log_path, f"created thread={thread_id or '-'} run={run_id}")
        _emit({"type": "viktor.run_started", "thread_id": thread_id, "run_id": run_id, "speed": speed})

        transient_errors = 0
        use_poll_fallback = False
        chunk = max(1, min(300, int(wait_chunk_seconds)))

        def on_heartbeat():
            _emit({"type": "viktor.heartbeat", "run_id": run_id})

        def on_progress(params: dict):
            msg = params.get("message") if isinstance(params.get("message"), str) else ""
            prog = params.get("progress")
            total = params.get("total")
            ev: dict = {"type": "viktor.progress", "run_id": run_id}
            if isinstance(prog, (int, float)) and not isinstance(prog, bool):
                ev["progress"] = prog
            if isinstance(total, (int, float)) and not isinstance(total, bool):
                ev["total"] = total
            if msg:
                ev["message"] = scrub(msg, 160)
            _emit(ev)

        while True:
            try:
                if use_poll_fallback:
                    time.sleep(poll_interval)
                    state = authed_call(
                        "get_run", {"run_id": run_id}, url=url, req_id=next_id(),
                        connect_timeout=HTTP_CONNECT_TIMEOUT, read_timeout=HTTP_READ_TIMEOUT,
                        on_heartbeat=on_heartbeat,
                    )
                else:
                    state = authed_call(
                        "wait_for_run", {"run_id": run_id, "timeout_seconds": chunk},
                        url=url, req_id=next_id(),
                        connect_timeout=HTTP_CONNECT_TIMEOUT,
                        read_timeout=max(HTTP_READ_TIMEOUT, min(chunk + 30.0, 90.0)),
                        on_heartbeat=on_heartbeat, on_progress=on_progress,
                    )
                transient_errors = 0
            except ToolError as exc:
                if exc.code == "wait_limit_exceeded" or "wait_limit_exceeded" in str(exc):
                    _log(log_path, f"wait_limit_exceeded on run={run_id}; switching to get_run polling")
                    use_poll_fallback = True
                    continue
                raise
            except TransportError as exc:
                if exc.http_status == 429 and "wait_limit_exceeded" in str(exc):
                    _log(log_path, f"HTTP 429 wait_limit_exceeded on run={run_id}; switching to get_run polling")
                    use_poll_fallback = True
                    continue
                if exc.retryable and transient_errors < MAX_TRANSIENT_WAIT_ERRORS:
                    transient_errors += 1
                    backoff = exc.retry_after if exc.retry_after is not None else min(10.0, 2.0 * transient_errors)
                    _log(log_path, f"transient wait error #{transient_errors} on run={run_id}: {exc}; sleeping {backoff:.1f}s")
                    time.sleep(min(30.0, max(0.5, backoff)))
                    continue
                raise

            status = _extract_status(state)
            timed_out = bool(state.get("wait_timed_out"))
            _emit({"type": "viktor.status", "run_id": run_id, "status": status or "unknown",
                   "wait_timed_out": timed_out})
            _log(log_path, f"run={run_id} status={status or 'unknown'} wait_timed_out={timed_out}")

            if timed_out or status in NON_TERMINAL_STATUSES:
                continue

            if status == "completed":
                terminal = True
                text, artifacts = _extract_markdown(state)
                if not text.strip():
                    for fetch_try in range(3):
                        try:
                            result = authed_call(
                                "get_run_result", {"run_id": run_id}, url=url, req_id=next_id(),
                                connect_timeout=HTTP_CONNECT_TIMEOUT, read_timeout=HTTP_READ_TIMEOUT,
                                on_heartbeat=on_heartbeat,
                            )
                            text, more_artifacts = _extract_markdown(result)
                            artifacts = more_artifacts or artifacts
                            break
                        except ToolError as exc:
                            if exc.code == "result_not_ready" and fetch_try < 2:
                                time.sleep(1.5)
                                continue
                            raise
                        except TransportError as exc:
                            if exc.retryable and fetch_try < 2:
                                backoff = exc.retry_after if exc.retry_after is not None else 2.0 * (fetch_try + 1)
                                _log(log_path, f"transient get_run_result error #{fetch_try + 1} on run={run_id}: {exc}")
                                time.sleep(min(15.0, max(0.5, backoff)))
                                continue
                            raise
                if not text.strip():
                    if artifacts:
                        msg = (
                            f"Viktor completed with artifact file(s) only ({', '.join(artifacts[:4])}) "
                            "and no final markdown answer"
                        )
                    else:
                        msg = "Viktor completed with no final markdown answer"
                    _log(log_path, f"run={run_id} failed: {msg}")
                    _emit({"type": "viktor.error", "run_id": run_id, "status": "completed", "message": msg})
                    return 1
                _log(log_path, f"run={run_id} completed chars={len(text)} artifacts={len(artifacts)}")
                _emit({
                    "type": "viktor.completed",
                    "thread_id": thread_id,
                    "run_id": run_id,
                    "status": "completed",
                    "speed": speed,
                    "text": text,
                    "artifacts": artifacts,
                })
                return 0

            terminal = True
            reason = _extract_run_error(state, status or "unknown")
            _log(log_path, f"run={run_id} terminal failure: {reason}")
            _emit({"type": "viktor.error", "run_id": run_id, "status": status or "failed", "message": reason})
            return 1

    except _Cancelled as cancel:
        remote_cancelled = False
        if run_id and not terminal:
            _log(log_path, f"received {cancel}; calling cancel_run on run={run_id}")
            with defer_stop():
                try:
                    authed_call(
                        "cancel_run", {"run_id": run_id}, url=url, req_id=next_id(),
                        connect_timeout=min(4.0, CANCEL_TIMEOUT),
                        read_timeout=CANCEL_TIMEOUT,
                        deadline=time.monotonic() + CANCEL_TIMEOUT,
                        allow_refresh=False,
                        margin=0.0,
                    )
                    remote_cancelled = True
                    _log(log_path, f"cancel_run succeeded for run={run_id}")
                except Exception as exc:
                    _log(log_path, f"cancel_run finished with {type(exc).__name__}: {exc}")
        _emit({"type": "viktor.cancelled", "run_id": run_id, "signal": str(cancel),
               "remote_cancelled": remote_cancelled})
        return 128 + cancel.signum

    except ViktorError as exc:
        msg = scrub(str(exc), 300)
        _log(log_path, f"error: {msg}")
        _emit({"type": "viktor.error", "run_id": run_id, "status": "failed", "message": msg})
        print(msg, file=sys.stderr, flush=True)
        return 1

    except Exception as exc:
        msg = scrub(f"Viktor runner error ({type(exc).__name__}): {exc}", 300)
        _log(log_path, f"unexpected error: {msg}")
        _emit({"type": "viktor.error", "run_id": run_id, "status": "failed", "message": msg})
        print(msg, file=sys.stderr, flush=True)
        return 1
