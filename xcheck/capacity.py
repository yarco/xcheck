"""May this lane spend from its quota pool now?

Each pool has one meter; only Claude's runs inference (a ~0.5k-token turn):

  codex   `codex app-server` JSON-RPC `account/rateLimits/read`  (5 h and weekly windows)
  claude  one minimal native `claude -p` turn; its rate_limit_event (the only meter that spends)
  grok    credits meter: CLI billing view, else GetGrokCreditsConfig as /usage reads it
  agy     `agy -p /usage --output-format json` (a client-side command: zero turns)
  opencode opt-in (no protocol meter)
  devin   no protocol meter
  cline   opt-in (no protocol meter)
  agentastic guest-only (no protocol meter)
  vibe    opt-in (no protocol meter)
  viktor  opt-in (no protocol meter)

A lane spends only when every window it draws on has more than the reserve
left: 10 %, or 5 + 5n % for the n occupied Agy permits observed at admission across runs
(capped at 90). A meter that cannot be read is `capacity-unknown`, a login the
provider rejects is `auth-required`; both skip the lane. There is no fallback
meter: a reading is trusted or the lane does not spend.
"""

from __future__ import annotations

import json
import math
import os
import re
import select
import shutil
import signal
import struct
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from .types import Lane

RESERVE = 10.0
TIMEOUT = 20.0     # per network call or local command
AGY_TIMEOUT = 90.0  # `agy -p /usage` may have to start Agy's language server first
CLAUDE_PROBE_TIMEOUT = 60.0  # one minimal native turn, startup included
CLAUDE_PROBE_PROMPT = "Reply with exactly: OK"  # replaces Claude Code's system prompt: ~0.5k input tokens
# Only a refused credential is auth-required; any other probe error is
# capacity-unknown. Observed: "Failed to authenticate. API Error: 401 OAuth
# access token is invalid." and "Not logged in · Please run /login".
CLAUDE_AUTH_FAILURE = re.compile(r"\b401\b|failed to authenticate|authentication_error|not logged in"
                                 r"|invalid bearer|token (?:has )?(?:expired|been revoked|is invalid)", re.I)
# `-p /usage` is a client-side command only from this release on; an older CLI
# would send it to a model as a prompt.
AGY_USAGE_SINCE = (1, 1, 11)


@dataclass(frozen=True)
class Reading:
    status: str  # eligible | reserve-low | auth-required | capacity-unknown
    note: str

    @property
    def ok(self) -> bool:
        return self.status == "eligible"


class LoginRequired(Exception):
    pass


def sharing(lane: Lane, roster) -> int:
    """Roster sharing for diagnostic capacity reads and pre-launch Agy rotation."""
    return sum(1 for other in roster if other.pool == lane.pool)


def reserve_for(lane: Lane, same_pool: int) -> float:
    return min(90.0, 5.0 + 5.0 * same_pool) if lane.kind == "agy" else RESERVE


def read(lane: Lane, same_pool: int = 1) -> Reading:
    """The lane's pool reading against its reserve. Never raises."""
    if lane.kind in ("opencode", "devin", "cline", "vibe", "viktor", "agentastic"):
        return Reading("eligible", f"{lane.kind}: no protocol meter; a quota error is the lane's error")
    reserve = reserve_for(lane, same_pool)
    try:
        windows = METERS[lane.kind](lane)
    except LoginRequired as e:
        return Reading("auth-required", str(e))
    except Exception as e:  # any unreadable meter fails closed
        return Reading("capacity-unknown", f"{lane.kind} meter unreadable: {type(e).__name__}: {e}")
    return judge(windows, reserve)


def judge(windows: dict[str, float], reserve: float) -> Reading:
    """Eligible only when the tightest window has more than `reserve` % left."""
    if not windows:
        return Reading("capacity-unknown", "meter reported no quota window")
    for name, left in windows.items():
        if not 0 <= left <= 100:
            return Reading("capacity-unknown", f"{name} reports {left}% left")
    name, left = min(windows.items(), key=lambda item: item[1])
    status = "eligible" if left > reserve else "reserve-low"
    return Reading(status, f"{name} {left:.0f}% left; reserve {reserve:g}%")


# ------------------------------------------------------------------ codex


def _codex(lane: Lane) -> dict[str, float]:
    return codex_windows(_rpc(["codex", "app-server", "--stdio"], [
        {"method": "initialize", "id": 1,
         "params": {"clientInfo": {"name": "xcheck", "title": "xcheck", "version": "2"}}},
        {"method": "initialized", "params": {}},
        {"method": "account/rateLimits/read", "id": 2},
    ], want=2))


def codex_windows(result: dict) -> dict[str, float]:
    limits = result["rateLimits"]
    return {f"{k} {limits[k]['windowDurationMins']}m": 100.0 - float(limits[k]["usedPercent"])
            for k in ("primary", "secondary") if limits.get(k)}


def _rpc(argv: list[str], messages: list[dict], want: int) -> dict:
    """Send JSON-RPC lines and return the result for id `want`. stdin stays
    open until the reply: the app server exits on EOF without answering."""
    p = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.DEVNULL, start_new_session=True)
    try:
        p.stdin.write(b"".join(json.dumps(m).encode() + b"\n" for m in messages))
        p.stdin.flush()
        deadline, buf = time.monotonic() + TIMEOUT, b""
        while (left := deadline - time.monotonic()) > 0:
            if not select.select([p.stdout], [], [], left)[0]:
                break
            chunk = os.read(p.stdout.fileno(), 65536)
            if not chunk:
                raise ValueError("codex app-server closed stdout before the rate-limit reply")
            *lines, buf = (buf + chunk).split(b"\n")
            for line in lines:
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if isinstance(msg, dict) and msg.get("id") == want:
                    if "error" in msg:
                        text = str((msg["error"] or {}).get("message", ""))
                        if re.search(r"auth|log ?in|unauthori[sz]ed|sign in", text, re.I):
                            raise LoginRequired("Codex login required: run codex login")
                        raise ValueError(f"app-server error: {text[:120]}")
                    return msg["result"]
        raise TimeoutError("no rate-limit reply from codex app-server")
    finally:
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            p.kill()
        p.wait()


# ------------------------------------------------------------------ claude


def _claude(lane: Lane) -> dict[str, float]:
    """One minimal native turn on the lane's model with xcheck's long-lived
    token; Claude Code's own `rate_limit_event` reports every window that
    model draws on. No Keychain parsing, HTTP meter, refresh or login."""
    from . import claude_token
    from .environment import lane_env
    from .types import Launch
    try:
        additions = claude_token.env()
    except claude_token.Missing as error:
        raise LoginRequired(str(error)) from None
    argv = [shutil.which("claude") or "claude", "-p", "--restricted", "--strict-mcp-config",
            "--mcp-config", '{"mcpServers":{}}', "--tools", "", "--permission-mode", "dontAsk",
            "--permission-prompts", "none", "--no-session-persistence", "--model", lane.model,
            "--effort", "low", "--system-prompt", CLAUDE_PROBE_PROMPT,
            "--output-format", "stream-json", "--verbose"]
    with tempfile.TemporaryDirectory(prefix="xcheck-claude-meter-") as tmp:
        stdout, code = _probe(argv, Path(tmp), lane_env(Launch([], None, env_set=additions), Path(tmp)))
    info, error = None, None
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        if event.get("type") == "rate_limit_event":
            info = event.get("rate_limit_info")  # the latest reading wins
        elif event.get("type") == "result" and event.get("is_error"):
            error = " ".join(str(event.get("result", "")).split())[:160]
    if error and CLAUDE_AUTH_FAILURE.search(error):
        raise LoginRequired(f"Claude refused xcheck's token: {claude_token.SETUP}")
    if code != 0 or error is not None:
        raise ValueError(f"Claude probe failed (exit {code}{'; ' + error if error else ''})")
    if info is not None:
        return claude_windows(info)
    raise ValueError("Claude probe reported no rate_limit_event")


def _probe(argv: list[str], cwd: Path, env: dict[str, str]) -> tuple[str, int]:
    """Run the probe in its own process group; any exit path (timeout, a lane
    stop signal) kills the whole group, never leaving a turn behind."""
    p = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.DEVNULL, text=True, start_new_session=True)
    try:
        stdout, _ = p.communicate("OK?", timeout=CLAUDE_PROBE_TIMEOUT)
        return stdout, p.returncode
    finally:
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        p.wait()


def claude_windows(info: dict) -> dict[str, float]:
    """`rate_limit_info`: each `unifiedWindows` utilization is the used
    fraction and a rejected window has nothing left. A rejected top-level
    status (a limit not listed as a window) and paid overage already in use
    both leave nothing: a review must never spend past the subscription.
    Any malformed field fails closed."""
    windows = info.get("unifiedWindows") if isinstance(info, dict) else None
    if not isinstance(windows, dict) or not windows:
        raise ValueError(f"Claude rate_limit_event has no unifiedWindows: {info!r}"[:200])
    left = {}
    for name, window in windows.items():
        if not isinstance(window, dict):
            raise ValueError(f"Claude window {name} malformed")
        used = window.get("utilization")
        if window.get("status") == "rejected":
            left[name] = 0.0
        elif isinstance(used, bool) or not isinstance(used, (int, float)):
            raise ValueError(f"Claude window {name} has no utilization")
        else:
            left[name] = round(100.0 * (1.0 - float(used)), 4)
    if info.get("status") == "rejected":
        left[f"{info.get('rateLimitType') or 'limit'} rejected"] = 0.0
    if info.get("isUsingOverage") is not False and "isUsingOverage" in info:
        left["paid overage in use"] = 0.0
    return left


# ------------------------------------------------------------------ grok


GROK_CREDITS_URL = "https://cli-chat-proxy.grok.com/v1/billing?format=credits"
GROK_WEB_CREDITS_URL = "https://grok.com/grok_api_v2.GrokBuildBilling/GetGrokCreditsConfig"
GROK_REJECTED = "Grok token rejected: run grok once to refresh it, or grok login"


def _grok(lane: Lane) -> dict[str, float]:
    from .adapters import GROK_AUTH_FILE
    try:
        records = json.loads(GROK_AUTH_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise LoginRequired("no Grok login: run grok login") from None
    logins = [r for r in records.values() if isinstance(r, dict) and r.get("key")]
    if not logins:
        raise LoginRequired("no Grok login: run grok login")
    key = max(logins, key=lambda r: str(r.get("create_time", "")))["key"]
    # A rejected token may only be stale: running `grok` once refreshes it.
    windows = grok_windows(_get(GROK_CREDITS_URL,
                               {"Authorization": f"Bearer {key}", "X-XAI-Token-Auth": "xai-grok-cli"},
                               GROK_REJECTED))
    if windows:
        return windows
    # The CLI credits view can name the weekly period and the balances without
    # a usage percent, even while usage is above zero, so its silence is not a
    # reading. Balances are not a quota. The same token's credits config, the
    # one behind /usage, is decoded the way grok.com's /usage decodes it.
    windows = grok_web_windows(_post(GROK_WEB_CREDITS_URL, {
        "Authorization": f"Bearer {key}", "Origin": "https://grok.com",
        "Referer": "https://grok.com/?_s=usage", "Accept": "*/*",
        "Content-Type": "application/grpc-web+proto", "x-grpc-web": "1",
        "x-user-agent": "connect-es/2.1.1",
    }, b"\x00\x00\x00\x00\x00", GROK_REJECTED))
    if not windows:
        raise ValueError("Grok credits view supplied neither creditUsagePercent nor GrokBuild usagePercent, "
                         "and GetGrokCreditsConfig supplied no readable unified-billing config; "
                         "quota reserve cannot be verified. Check Grok /usage and recheck "
                         "xcheck capacity --lanes grok:grok-4.7:xhigh before a fresh run")
    return windows


def grok_windows(payload: dict) -> dict[str, float]:
    """The account meter and the Grok Build product meter; either can bind."""
    config = payload["config"]
    period = str((config.get("currentPeriod") or {}).get("type", "")).removeprefix("USAGE_PERIOD_TYPE_").lower()
    windows = {f"{period or 'period'} GrokBuild {i}": 100.0 - float(p["usagePercent"])
               for i, p in enumerate(config.get("productUsage") or [])
               if isinstance(p, dict) and p.get("product") == "GrokBuild"}
    if config.get("creditUsagePercent") is not None:
        windows[f"{period or 'period'} credits"] = 100.0 - float(config["creditUsagePercent"])
    return windows  # keep every window until judge validates it, then takes the minimum


def grok_web_windows(data: bytes) -> dict[str, float]:
    """Used-percent from GetGrokCreditsConfig, read the way grok.com's /usage reads it.

    One gRPC-web data frame holds the response; its field 1 is the credits
    config. The config's fields, from the web client's schema: 1
    creditUsagePercent (float), 7 productUsage (repeated {1 product, 2
    usagePercent}), 8 currentPeriod ({1 type, …}), 11 isUnifiedBillingUser.
    Like the web client, a unified-billing config without field 1 has used
    0%: proto3 omits a zero float, and every observed percent is a whole
    number, so a week's usage under 1% arrives as no field. Grok shows no
    percent for a config that is not unified billing, and neither does this.
    Any frame or message that does not parse cleanly, a missing config, or
    a percent outside 0..100 supplies nothing. Balances are not consulted.
    """
    frames: list[bytes] = []
    index = 0
    while index + 5 <= len(data):
        length = int.from_bytes(data[index + 1:index + 5], "big")
        end = index + 5 + length
        if end > len(data):
            return {}
        if data[index] & 0x80 == 0:
            frames.append(data[index + 5:end])
        index = end
    if index != len(data) or len(frames) != 1:
        return {}
    response = _pb_fields(frames[0])
    configs = [v for f, w, v in response or () if f == 1 and w == 2]
    if len(configs) != 1 or (config := _pb_fields(configs[0])) is None:
        return {}
    if not any(f == 11 and w == 0 and v == 1 for f, w, v in config):
        return {}
    used = [v for f, w, v in config if f == 1 and w == 5] or [0.0]
    period = "credits"
    for f, w, v in config:
        if f == 7 and w == 2:
            product = _pb_fields(v)
            if product is None:
                return {}
            used += [x for g, k, x in product if g == 2 and k == 5]
        elif f == 8 and w == 2:
            current = _pb_fields(v)
            if current is None:
                return {}
            if any(g == 1 and k == 0 and x == 2 for g, k, x in current):  # USAGE_PERIOD_TYPE_WEEKLY
                period = "weekly credits"
    if not all(math.isfinite(u) and 0.0 <= u <= 100.0 for u in used):
        return {}
    return {period: 100.0 - max(used)}


def _pb_fields(data: bytes) -> list[tuple[int, int, object]] | None:
    """One protobuf message's top-level fields as (number, wire type, value),
    or None when the bytes are not a clean message. Varints are ints,
    fixed32 is a float, length-delimited values stay bytes."""
    fields: list[tuple[int, int, object]] = []
    index = 0
    while index < len(data):
        parsed = _varint(data, index)
        if parsed is None or parsed[0] >> 3 == 0:
            return None
        key, index = parsed
        field, wire = key >> 3, key & 0x07
        if wire == 0:
            parsed = _varint(data, index)
            if parsed is None:
                return None
            value, index = parsed
        elif wire == 1:
            if index + 8 > len(data):
                return None
            value, index = data[index:index + 8], index + 8
        elif wire == 2:
            parsed = _varint(data, index)
            if parsed is None or parsed[1] + parsed[0] > len(data):
                return None
            value, index = data[parsed[1]:parsed[1] + parsed[0]], parsed[1] + parsed[0]
        elif wire == 5:
            if index + 4 > len(data):
                return None
            value, index = struct.unpack_from("<f", data, index)[0], index + 4
        else:
            return None
        fields.append((field, wire, value))
    return fields


def _varint(data: bytes, index: int) -> tuple[int, int] | None:
    value = shift = 0
    while index < len(data) and shift < 64:
        byte = data[index]
        index += 1
        value |= (byte & 0x7F) << shift
        if byte & 0x80 == 0:
            return value, index
        shift += 7
    return None


# ------------------------------------------------------------------ agy


# Optional machine-local per-account egress helper (settings key agy_egress_command).
AGY_EGRESS: Path | None = None


def _agy_argv(args: list[str]) -> list[str]:
    if AGY_EGRESS is None:
        return ["agy", *args]
    real = Path.home() / ".local/bin/agy"
    agy_bin = str(real) if real.is_file() else (shutil.which("agy") or "agy")
    return [str(AGY_EGRESS), "exec", "--mode", "strict", "--live-cli", "--seatbelt", "--", agy_bin, *args]


def _agy(lane: Lane) -> dict[str, float]:
    probe = subprocess.run(_agy_argv(["--version"]), capture_output=True, text=True, timeout=TIMEOUT)
    if probe.returncode:
        raise ValueError(f"agy --version failed (exit {probe.returncode})")
    version = probe.stdout.strip()
    match = re.fullmatch(r"(?:agy\s+)?v?(\d+)\.(\d+)\.(\d+)", version, re.I)
    if not match:
        raise ValueError("unrecognized agy --version output")
    if tuple(map(int, match.groups())) < AGY_USAGE_SINCE:
        raise ValueError(f"agy {version} predates the zero-turn /usage command")
    p = subprocess.run(_agy_argv(["-p", "/usage", "--output-format", "json", "--print-timeout", "90s"]),
                       capture_output=True, timeout=AGY_TIMEOUT)
    if re.search(rb"select login method|not logged into antigravity", p.stdout + p.stderr, re.I):
        raise LoginRequired("Agy login required: run agy login")
    report = json.loads(p.stdout)
    if report.get("status") != "SUCCESS" or (report.get("command") or {}).get("name") != "usage":
        raise ValueError(f"agy /usage returned status {report.get('status')!r}")
    return agy_windows(report["command"]["data"], lane.model)


def agy_buckets(model: str) -> tuple[str, ...]:
    """The /usage buckets an Agy model draws on. Argon has its own weekly-only
    bucket; every other Gemini model (Neon, Carbon, Hydrogen) draws the shared
    5 h and weekly buckets, and /usage reports no per-model bucket for them."""
    return ("gemini-argon-wtu-weekly",) if "argon" in model else ("gemini-5h", "gemini-weekly")


def agy_windows(data: dict, model: str) -> dict[str, float]:
    """The standard Gemini pool has a 5 h and a weekly bucket; Argon models draw
    on a separate weekly-only bucket. A disabled bucket (its fraction is
    meaningless while the weekly one is exhausted) is left out; a missing
    bucket is an error."""
    if not model.startswith("gemini-"):
        raise ValueError("Agy's ACP server supports only Gemini selectors")
    buckets = {b["id"]: b for g in data["groups"] for b in g.get("buckets") or []}
    names = agy_buckets(model)
    return {name: 100.0 * float(buckets[name]["remaining_fraction"])
            for name in names if not buckets[name].get("disabled")}


# Machine-local account rotator (settings key agy_rotate_command), None when not configured.
# Called as `<cmd> auto --need B1,B2 --above PCT`: it keeps the current Antigravity login when
# every needed bucket has more than PCT % left, else switches the whole account (ACP login and
# the agy CLI login the meter reads) to one that does. Exit 0 = a qualifying login is current.
AGY_ROTATE: Path | None = None
ROTATE_TIMEOUT = 900.0
ROTATE_TERM_GRACE = 30.0


def rotate_agy(lanes, forced=()) -> dict | None:
    """Before any Agy lane is admitted: when a selected Agy lane is under its reserve, ask the
    rotator once for one account covering every selected Agy lane's buckets above the run's Agy
    reserve. Lane admission still reads its own pool afterwards and decides. Never raises."""
    lanes = list(lanes)
    agy = [l for l in lanes if l.kind == "agy" and l.name not in forced]
    if AGY_ROTATE is None or not agy:
        return None
    low = {l.name: r.note for l in agy if (r := read(l, sharing(l, lanes))).status == "reserve-low"}
    if not low:
        return None
    need = sorted({b for l in agy for b in agy_buckets(l.model)})
    above = max(reserve_for(l, sharing(l, lanes)) for l in agy)
    argv = [str(AGY_ROTATE), "auto", "--need", ",".join(need), "--above", f"{above:g}"]
    try:
        proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, stdin=subprocess.DEVNULL, start_new_session=True)
        try:
            stdout, stderr = proc.communicate(timeout=ROTATE_TIMEOUT)
            code, out = proc.returncode, stdout + stderr
        except subprocess.TimeoutExpired:
            # Give agy-rotate's SIGTERM handler time to execute credential rollback
            # before escalating to SIGKILL.
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except OSError:
                proc.terminate()
            try:
                proc.communicate(timeout=ROTATE_TERM_GRACE)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except OSError:
                    proc.kill()
                try:
                    proc.communicate(timeout=5)
                except subprocess.TimeoutExpired:
                    pass
            code, out = None, "rotator did not finish: TimeoutExpired"
    except OSError as e:
        code, out = None, f"rotator did not finish: {type(e).__name__}"
    return {"trigger": low, "need": need, "above": above, "exit": code,
            "output": [line for line in out.strip().splitlines() if line.strip()][-5:]}


# ------------------------------------------------------------------ shared


def _get(url: str, headers: dict, rejected: str, *, timeout: float = TIMEOUT) -> dict:
    return json.loads(_read(url, headers, rejected, timeout=timeout))


def _post(url: str, headers: dict, body: bytes, rejected: str, *, timeout: float = TIMEOUT) -> bytes:
    return _read(url, headers, rejected, body=body, timeout=timeout)


def _read(url: str, headers: dict, rejected: str, *, body: bytes | None = None,
          timeout: float = TIMEOUT) -> bytes:
    req = urllib.request.Request(url, data=body, headers={**headers, "User-Agent": "xcheck-capacity/2"},
                                 method="POST" if body is not None else "GET")
    # Never route Claude/Grok capacity meters through an inherited orchestrator proxy.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            raise LoginRequired(rejected) from None
        raise


METERS = {"codex": _codex, "claude": _claude, "grok": _grok, "agy": _agy}
