"""Viktor optional cloud MCP lane: selectors, OAuth custody, packaging, SSE client, cancellation and blind runs."""
from __future__ import annotations

import io
import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_xcheck as support  # noqa: E402
from xcheck import activity, adapters, blind, capacity, doctor, environment, files, lane, run, settlement, validate, view, viktor  # noqa: E402
from xcheck.types import Lane, Launch  # noqa: E402

TOKEN_A = "eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiJ0ZXN0In0.sigA_SECRET_TOKEN"
TOKEN_B = "eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiJ0ZXN0In0.sigB_SECRET_TOKEN"


class FakeViktorServer:
    """In-process Streamable HTTP MCP server for deterministic zero-credit tests."""

    def __init__(self, *, valid_tokens: set[str] | None = None,
                 sse: bool = True,
                 list_threads_fail_once: bool = False,
                 wait_outcomes: list[dict | str] | None = None,
                 result_payload: dict | None = None,
                 result_fail_once_status: int | None = None,
                 hold_wait_event: threading.Event | None = None,
                 wait_entered: threading.Event | None = None,
                 heartbeat_count: int = 2,
                 progress_event: dict | None = None,
                 list_threads_payload: dict | None = None,
                 chunked: bool = False):
        self.valid_tokens = set(valid_tokens or {TOKEN_A})
        self.sse = sse
        self.chunked = chunked
        self.list_threads_fail_once = list_threads_fail_once
        self.wait_outcomes = list(wait_outcomes if wait_outcomes is not None else [{"status": "completed"}])
        self.result_payload = result_payload if result_payload is not None else {
            "markdown": "### 1) VERDICT\nReviewed staged packet cleanly.\n\nPROOF: MANIFEST_TAIL_TOKEN: tok-viktor\nRESULT_COMPLETE",
            "artifacts": [],
        }
        self.result_fail_once_status = result_fail_once_status
        self.hold_wait_event = hold_wait_event
        self.wait_entered = wait_entered
        self.heartbeat_count = heartbeat_count
        self.progress_event = progress_event
        self.list_threads_payload = list_threads_payload if list_threads_payload is not None else {
            "threads": [], "has_more": False
        }
        self.calls: list[tuple[str, dict, str]] = []
        self.cancelled_runs: list[str] = []
        self._list_attempts = 0
        self._result_attempts = 0
        self._lock = threading.Lock()
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def url(self) -> str:
        assert self._server is not None
        host, port = self._server.server_address
        return f"http://{host}:{port}/mcp"

    def start(self) -> "FakeViktorServer":
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format, *args):
                return

            def _send_json(self, code: int, payload: dict, extra_headers: dict | None = None):
                body = json.dumps(payload).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                for k, v in (extra_headers or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(body)
                self.wfile.flush()

            def _send_rpc(self, req_id, result: dict, *, is_error: bool = False, heartbeats: int = 0,
                          progress: dict | None = None):
                rpc = {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [{"type": "text", "text": json.dumps(result)}],
                        "structuredContent": result,
                        "isError": is_error,
                    },
                }
                if not outer.sse:
                    self._send_json(200, rpc)
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                if outer.chunked:
                    self.send_header("Transfer-Encoding", "chunked")
                self.send_header("Connection", "close")
                self.end_headers()

                def write_chunk(raw_bytes: bytes) -> None:
                    if not outer.chunked:
                        self.wfile.write(raw_bytes)
                        self.wfile.flush()
                        return
                    for i in range(0, len(raw_bytes), 19):
                        part = raw_bytes[i:i + 19]
                        self.wfile.write(f"{len(part):x}\r\n".encode("ascii") + part + b"\r\n")
                        self.wfile.flush()

                for idx in range(heartbeats):
                    write_chunk(f": ping - {idx}\r\n\r\n".encode("utf-8"))
                if progress is not None:
                    note = {"jsonrpc": "2.0", "method": "notifications/progress", "params": progress}
                    write_chunk(f"event: message\r\ndata: {json.dumps(note)}\r\n\r\n".encode("utf-8"))
                write_chunk(f"event: message\r\ndata: {json.dumps(rpc)}\r\n\r\n".encode("utf-8"))
                if outer.chunked:
                    self.wfile.write(b"0\r\n\r\n")
                    self.wfile.flush()

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or "0")
                raw = self.rfile.read(length)
                req = json.loads(raw.decode("utf-8"))
                req_id = req.get("id")
                params = req.get("params") or {}
                tool = params.get("name", "")
                args = params.get("arguments") or {}
                auth = self.headers.get("Authorization") or ""
                token = auth.removeprefix("Bearer ").strip() if auth.startswith("Bearer ") else ""
                with outer._lock:
                    outer.calls.append((tool, args, token))
                    valid = token in outer.valid_tokens
                if not valid:
                    self._send_json(401, {"detail": {"error": "invalid_api_key", "message": "Unauthorized"}})
                    return
                if tool == "list_threads":
                    with outer._lock:
                        outer._list_attempts += 1
                        fail = outer.list_threads_fail_once and outer._list_attempts == 1
                    if fail:
                        self._send_json(500, {"detail": "Internal Server Error"})
                        return
                    self._send_rpc(req_id, outer.list_threads_payload, heartbeats=outer.heartbeat_count)
                    return
                if tool == "create_thread":
                    self._send_rpc(req_id, {
                        "thread": {"id": "thr_123"},
                        "message": {"id": "msg_123"},
                        "run": {"id": "run_123", "status": "queued"},
                    })
                    return
                if tool == "wait_for_run":
                    if outer.wait_entered is not None:
                        outer.wait_entered.set()
                    if outer.hold_wait_event is not None:
                        self.send_response(200)
                        self.send_header("Content-Type", "text/event-stream")
                        self.send_header("Connection", "close")
                        self.end_headers()
                        while not outer.hold_wait_event.is_set():
                            try:
                                self.wfile.write(b": ping - hold\r\n\r\n")
                                self.wfile.flush()
                            except OSError:
                                return
                            outer.hold_wait_event.wait(0.05)
                        return
                    with outer._lock:
                        outcome = outer.wait_outcomes.pop(0) if outer.wait_outcomes else {"status": "completed"}
                    if outcome == "401":
                        self._send_json(401, {"detail": "token expired"})
                        return
                    if outcome == "502":
                        self._send_json(502, {"detail": "bad gateway"})
                        return
                    if outcome == "wait_limit_exceeded":
                        self._send_rpc(req_id, {
                            "error": "wait_limit_exceeded",
                            "message": "8 waits already open",
                            "http_status": 429,
                        }, is_error=True)
                        return
                    assert isinstance(outcome, dict)
                    self._send_rpc(
                        req_id, outcome,
                        heartbeats=outer.heartbeat_count,
                        progress=outer.progress_event,
                    )
                    return
                if tool == "get_run":
                    with outer._lock:
                        outcome = outer.wait_outcomes.pop(0) if outer.wait_outcomes else {"status": "completed"}
                    assert isinstance(outcome, dict)
                    self._send_rpc(req_id, outcome)
                    return
                if tool == "get_run_result":
                    with outer._lock:
                        outer._result_attempts += 1
                        fail_status = (
                            outer.result_fail_once_status
                            if outer.result_fail_once_status and outer._result_attempts == 1
                            else None
                        )
                    if fail_status is not None:
                        self._send_json(fail_status, {"detail": "transient upstream error"})
                        return
                    self._send_rpc(req_id, outer.result_payload)
                    return
                if tool == "cancel_run":
                    rid = args.get("run_id")
                    with outer._lock:
                        if isinstance(rid, str):
                            outer.cancelled_runs.append(rid)
                    self._send_rpc(req_id, {"run_id": rid, "status": "cancelled"})
                    return
                self._send_rpc(req_id, {"error": "unknown_tool", "message": tool}, is_error=True)

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None


def _keychain_blob(url: str, token: str = TOKEN_A, *, expires_at: float | None = None,
                   refresh: str = "rt_secret") -> str:
    if expires_at is None:
        expires_at = (time.time() + 600) * 1000
    entry: dict = {
        "serverName": "viktor",
        "serverUrl": url,
        "accessToken": token,
        "refreshToken": refresh,
        "expiresAt": expires_at,
        "scope": "viktor.mcp",
    }
    return json.dumps({"mcpOAuth": {"viktor|abcd": entry}})


def _stage_packet(base: Path, *, token: str = "MANIFEST_TAIL_TOKEN: tok-viktor",
                  extra_files: dict[str, str | bytes] | None = None) -> Path:
    base.mkdir(parents=True, exist_ok=True)
    (base / "PACKET.md").write_text(
        "The operator convened this review. evidence/ holds the operator's own files.\n"
        "Inspect evidence/src/app.py and report findings.\n"
        "Proof target: evidence/manifest-tail.txt\n",
        encoding="utf-8",
    )
    (base / "PROMPT.md").write_text(
        "RESULT_REQUIRE: VERDICT\n"
        "1) VERDICT\n"
        "6) PROOF: <exact last non-empty line>\n"
        "RESULT_COMPLETE\n",
        encoding="utf-8",
    )
    ev = base / "evidence"
    (ev / "src").mkdir(parents=True, exist_ok=True)
    (ev / "src" / "app.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    for rel, body in (extra_files or {}).items():
        target = ev / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(body, bytes):
            target.write_bytes(body)
        else:
            target.write_text(body, encoding="utf-8")
    (ev / "manifest-tail.txt").write_text(f"review packet tail\n{token}\n", encoding="utf-8")
    return base


class ViktorSelectorsAndPolicy(unittest.TestCase):
    def test_selectors_pool_optional_status_and_blind_family(self):
        smarter = adapters.parse_lane("viktor:smarter")
        faster = adapters.parse_lane("viktor:faster")
        self.assertEqual(smarter, Lane("viktor", "smarter", ""))
        self.assertEqual(faster, Lane("viktor", "faster", ""))
        self.assertEqual(smarter.name, "viktor-smarter")
        self.assertEqual(faster.name, "viktor-faster")
        self.assertEqual(smarter.pool, "viktor")
        self.assertEqual(faster.pool, "viktor")
        self.assertNotIn("viktor", {l.kind for l in adapters.DEFAULT_ROSTER})
        self.assertNotIn("viktor", {l.kind for l in adapters.PINNED_OPT_IN})
        self.assertEqual(blind.model_family(smarter), "viktor-smarter")
        self.assertEqual(blind.model_family(faster), "viktor-faster")
        for bad in ("viktor:kimi", "viktor:smarter:high", "viktor:faster:low", "viktor:../evil", "viktor:"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                adapters.parse_lane(bad)

    def test_capacity_has_no_protocol_meter_and_env_scrubs_viktor_vars(self):
        reading = capacity.read(Lane("viktor", "smarter"))
        self.assertEqual(reading.status, "eligible")
        self.assertIn("no protocol meter", reading.note)
        hostile = {
            "VIKTOR_API_KEY": "zt_live_sk_supersecret",
            "VIKTOR_MCP_URL": "https://evil.example/mcp",
            "CLAUDE_CONFIG_DIR": "/other",
            "HTTPS_PROXY": "http://127.0.0.1:9999",
        }
        with patch.dict(os.environ, hostile):
            for kind in ("viktor", "codex", "claude"):
                env = environment.lane_env(Launch([], None, kind=kind), Path("/tmp"))
                for key in hostile:
                    self.assertNotIn(key, env, (kind, key))

    def test_message_explains_embedded_cloud_files_web_policy_and_blind_rules(self):
        live = run._message(True, "viktor", blind=False)
        packet = run._message(False, "viktor", blind=True)
        self.assertIn("remote cloud sandbox", live)
        self.assertIn("embedded verbatim copies", live)
        self.assertIn("downloadable artifact file", live)
        self.assertIn("Search the web", live)
        self.assertIn("RESULT_COMPLETE", live)
        self.assertIn("Do not use web search, cloud browser, or web fetch tools", packet)
        self.assertIn("Do not identify which lane you are", packet)

    def test_viktor_message_avoids_after_all_tools_contradiction_and_overrides_prompt(self):
        for web in (True, False):
            for is_blind in (True, False):
                msg = run._message(web, "viktor", blind=is_blind)
                self.assertNotIn("Print your complete answer as your final message after all tools", msg)
                self.assertIn("ends the run immediately", msg)
                self.assertIn("See final message", msg)
                self.assertIn("after all tools", msg)  # explicit override referencing PROMPT.md's phrasing
                self.assertIn("RESULT_COMPLETE", msg)
                self.assertIn("RESULT_INVALID", msg)
        # Local CLI/ACP lanes keep the unchanged post-tool final-message rule.
        for kind in ("codex", "claude", "grok", "agy", "opencode", "devin", "cline", "vibe"):
            self.assertIn("Print your complete answer as your final message after all tools",
                          run._message(True, kind, blind=False))


class ViktorAuthCustody(unittest.TestCase):
    def test_keychain_errors_and_url_binding_never_leak_tokens(self):
        def fake_run(code, stdout=""):
            return subprocess.CompletedProcess(viktor.KEYCHAIN_CMD, code, stdout, "")

        for code, expect in ((44, "no Claude Code credentials"), (36, "locked"), (51, "security exit 51")):
            with patch.object(viktor.subprocess, "run", return_value=fake_run(code)):
                with self.assertRaises(viktor.AuthError) as ctx:
                    viktor.read_oauth_entry()
                self.assertIn(expect, str(ctx.exception))

        # Reject a hijacked serverUrl even if serverName says "viktor".
        hijacked = json.dumps({"mcpOAuth": {"viktor|evil": {
            "serverName": "viktor",
            "serverUrl": "https://evil.example/mcp",
            "accessToken": TOKEN_A,
        }}})
        with patch.object(viktor.subprocess, "run", return_value=fake_run(0, hijacked)):
            with self.assertRaises(viktor.AuthError) as ctx:
                viktor.read_oauth_entry()
            self.assertNotIn(TOKEN_A, str(ctx.exception))

        # Accept exact URL match and never expose tokens in scrub().
        scrubbed = viktor.scrub(f"Authorization: Bearer {TOKEN_A} key zt_live_sk_abc123456789")
        self.assertNotIn(TOKEN_A, scrubbed)
        self.assertNotIn("zt_live_sk_", scrubbed)

    def test_token_freshness_and_native_refresh_without_hand_rolling_oauth(self):
        now = 1_700_000_000.0
        self.assertTrue(viktor.is_token_fresh({"accessToken": TOKEN_A, "expiresAt": (now + 300) * 1000}, now_s=now))
        self.assertFalse(viktor.is_token_fresh({"accessToken": TOKEN_A, "expiresAt": (now + 30) * 1000}, now_s=now))
        self.assertTrue(viktor.is_token_fresh(
            {"accessToken": TOKEN_A, "expiresAt": (now + 30) * 1000}, now_s=now, margin=0.0))
        for bad_exp in (True, 0, -5, float("nan"), "12345"):
            self.assertFalse(viktor.is_token_fresh({"accessToken": TOKEN_A, "expiresAt": bad_exp}, now_s=now))

        # Expired token triggers native `claude mcp get viktor` once, then re-reads Keychain.
        state = {"blob": _keychain_blob(viktor.MCP_URL, TOKEN_A, expires_at=(time.time() - 5) * 1000)}
        refresh_calls = []

        def fake_security(*_a, **_kw):
            return subprocess.CompletedProcess(viktor.KEYCHAIN_CMD, 0, state["blob"], "")

        def fake_refresh(*, timeout=45.0):
            refresh_calls.append(timeout)
            state["blob"] = _keychain_blob(viktor.MCP_URL, TOKEN_B, expires_at=(time.time() + 900) * 1000)

        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(files, "ROOT", Path(tmp)), \
                patch.object(viktor.subprocess, "run", side_effect=fake_security), \
                patch.object(viktor, "refresh_oauth_native", side_effect=fake_refresh):
            tok = viktor.get_token()
            self.assertEqual(tok, TOKEN_B)
            self.assertEqual(len(refresh_calls), 1)
            # Second call sees fresh token and does not refresh again.
            self.assertEqual(viktor.get_token(), TOKEN_B)
            self.assertEqual(len(refresh_calls), 1)


class ViktorPackaging(unittest.TestCase):
    def test_package_preserves_paths_dynamic_fences_and_orders_proof_target_last(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = _stage_packet(
                Path(tmp) / "work",
                extra_files={
                    "docs/readme.md": "````markdown\n```python\nprint('hi')\n```\n````\n",
                    "z_last.txt": "alphabetically after manifest-tail\n",
                },
            )
            packaged = viktor.package_packet(work, "Preamble instructions.")
            self.assertIn("=== FILE: PACKET.md ===", packaged)
            self.assertIn("=== FILE: PROMPT.md ===", packaged)
            self.assertIn("=== FILE: evidence/src/app.py ===", packaged)
            self.assertIn("=== FILE: evidence/docs/readme.md ===", packaged)
            self.assertIn("=== FILE: evidence/manifest-tail.txt ===", packaged)
            # Proof target must appear after z_last.txt (staged last).
            self.assertGreater(
                packaged.index("=== FILE: evidence/manifest-tail.txt ==="),
                packaged.index("=== FILE: evidence/z_last.txt ==="),
            )
            # File containing 4 backticks gets a 5-backtick fence.
            self.assertIn("`````\n````markdown", packaged)
            self.assertIn("MANIFEST_TAIL_TOKEN: tok-viktor", packaged)

    def test_package_refuses_oversized_binary_and_symlink_inputs_before_spend(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Oversized packet fails closed via adapters.Unavailable in launch()
            big = _stage_packet(root / "big", extra_files={"blob.txt": "x" * (viktor.MAX_MESSAGE_CHARS + 50)})
            msg = root / "message.txt"
            msg.write_text("Preamble\n", encoding="utf-8")
            log = root / "lane" / "harness.log"
            log.parent.mkdir()
            with self.assertRaises(adapters.Unavailable) as ctx:
                viktor.launch(Lane("viktor", "smarter"), big, msg, log, True)
            self.assertIn("100,000-char", str(ctx.exception))

            # Non-UTF-8 file fails closed
            binary = _stage_packet(root / "bin", extra_files={"img.bin": b"\xff\xfe\x00\x80"})
            with self.assertRaises(adapters.Unavailable) as ctx:
                viktor.launch(Lane("viktor", "smarter"), binary, msg, log, True)
            self.assertIn("non-UTF-8", str(ctx.exception))

            # Symlink fails closed
            sym = _stage_packet(root / "sym")
            (sym / "evidence" / "link.txt").symlink_to(sym / "PACKET.md")
            with self.assertRaises(adapters.Unavailable) as ctx:
                viktor.launch(Lane("viktor", "smarter"), sym, msg, log, True)
            self.assertIn("symlink", str(ctx.exception))

    def test_package_packet_appends_delivery_reminder_and_defaults_to_real_viktor_preamble(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = _stage_packet(Path(tmp) / "work")
            default_packaged = viktor.package_packet(work)
            explicit_packaged = viktor.package_packet(work, run._message(True, "viktor", blind=True))
            self.assertEqual(default_packaged, explicit_packaged)
            end_marker = "--- END OF STAGED PACKET FILES ---"
            self.assertIn(end_marker, default_packaged)
            after_files = default_packaged.split(end_marker, 1)[1]
            self.assertIn(viktor.DELIVERY_REMINDER, after_files)
            self.assertIn("See final message", after_files)
            self.assertIn("ends the run immediately", after_files)
            # Proof target remains last inside the staged files block, before the closing reminder.
            staged_block = default_packaged.split(end_marker, 1)[0]
            self.assertGreater(
                staged_block.index("=== FILE: evidence/manifest-tail.txt ==="),
                staged_block.index("=== FILE: evidence/src/app.py ==="),
            )
            # Tight max_chars counts the closing reminder too and fails closed.
            with self.assertRaises(viktor.PayloadTooLarge):
                viktor.package_packet(work, max_chars=len(default_packaged) - 1)

    def test_package_packet_order_seed_permutes_evidence_deterministically_with_proof_target_last(self):
        extra = {f"mod_{i}.py": f"VAL = {i}\n" for i in range(1, 7)}
        with tempfile.TemporaryDirectory() as tmp:
            work = _stage_packet(Path(tmp) / "work", extra_files=extra)
            before_disk = sorted(p.relative_to(work).as_posix() for p in work.rglob("*") if p.is_file())
            p_a1 = viktor.package_packet(work, order_seed="seed-lane-alpha")
            p_a2 = viktor.package_packet(work, order_seed="seed-lane-alpha")
            p_b = viktor.package_packet(work, order_seed="seed-lane-beta")
            after_disk = sorted(p.relative_to(work).as_posix() for p in work.rglob("*") if p.is_file())
            self.assertEqual(before_disk, after_disk)
            self.assertEqual(p_a1, p_a2)
            self.assertNotEqual(p_a1, p_b)
            for packaged in (p_a1, p_b):
                headers = [line for line in packaged.splitlines() if line.startswith("=== FILE: ")]
                self.assertEqual(headers[0], "=== FILE: PACKET.md ===")
                self.assertEqual(headers[1], "=== FILE: PROMPT.md ===")
                self.assertEqual(headers[-1], "=== FILE: evidence/manifest-tail.txt ===")
                self.assertEqual(len(headers), 2 + 1 + len(extra) + 1)


class ViktorLiveFakeTransport(unittest.TestCase):
    def _patch_auth(self, url: str, token: str = TOKEN_A, expires_at: float | None = None):
        blob = _keychain_blob(url, token, expires_at=expires_at)
        return patch.object(
            viktor.subprocess, "run",
            return_value=subprocess.CompletedProcess(viktor.KEYCHAIN_CMD, 0, blob, ""),
        )

    def test_zero_credit_admission_handles_sse_pings_and_transient_500(self):
        srv = FakeViktorServer(list_threads_fail_once=True, heartbeat_count=2).start()
        self.addCleanup(srv.stop)
        with self._patch_auth(srv.url):
            self.assertIsNone(viktor.admission(Lane("viktor", "smarter"), url=srv.url, timeout=15.0))
        called_tools = [name for name, _, _ in srv.calls]
        self.assertEqual(called_tools, ["list_threads", "list_threads"])
        self.assertNotIn("create_thread", called_tools)

    def test_chunked_sse_splits_json_across_chunks_cleanly(self):
        srv = FakeViktorServer(chunked=True, heartbeat_count=2).start()
        self.addCleanup(srv.stop)
        with self._patch_auth(srv.url):
            data = viktor.mcp_call("get_run_result", {"run_id": "run_123"}, TOKEN_A, url=srv.url)
        self.assertIn("RESULT_COMPLETE", data["markdown"])
        self.assertIn("MANIFEST_TAIL_TOKEN: tok-viktor", data["markdown"])

    def test_admission_fails_closed_on_401_and_doctor_stays_green_without_viktor(self):
        srv = FakeViktorServer(valid_tokens={"other_token"}).start()
        self.addCleanup(srv.stop)
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(files, "ROOT", Path(tmp)), \
                self._patch_auth(srv.url, TOKEN_A), \
                patch.object(viktor, "refresh_oauth_native"):
            problem = viktor.admission(Lane("viktor", "smarter"), url=srv.url, timeout=10.0)
        self.assertIsNotNone(problem)
        self.assertIn("auth-required", problem)
        self.assertNotIn(TOKEN_A, problem)

        # Default doctor must NOT call viktor.admission or fail when Viktor isn't configured.
        with patch.object(viktor, "admission", side_effect=AssertionError("doctor must not probe optional Viktor")):
            helps = {tuple(cmd): (REPO / "tests/fixtures/cli-help" / f"{k.replace(' ', '-')}.txt").read_text()
                     for k, (cmd, _) in adapters.HELP_COMMANDS.items()}

            def fake_sub(cmd, **_kw):
                if tuple(cmd) in helps:
                    return subprocess.CompletedProcess(cmd, 0, helps[tuple(cmd)], "")
                if cmd[-2:] == ["version", "--json"]:
                    return subprocess.CompletedProcess(cmd, 0, json.dumps({"currentVersion": "9.9.9"}), "")
                if cmd[:2] == ["grok", "models"]:
                    return subprocess.CompletedProcess(cmd, 0, "  * grok-4.7\n", "")
                if cmd[:2] == ["devin", "models"]:
                    return subprocess.CompletedProcess(cmd, 0, support.devin_catalog(), "")
                return subprocess.CompletedProcess(cmd, 0, "", "")

            with tempfile.TemporaryDirectory() as tmp, \
                    patch.object(doctor.install, "source_root", return_value=REPO), \
                    patch.object(doctor.install, "installed_digest", return_value=doctor.install.digest(REPO)), \
                    patch.object(doctor.subprocess, "run", side_effect=fake_sub), \
                    patch.object(adapters, "unavailable", return_value=None), \
                    patch.object(doctor.grok, "probe_session", return_value=support.grok_probe_ok(Path(tmp))), \
                    patch.object(doctor.models, "discover", return_value={"providers": {}, "models": []}), \
                    patch.object(doctor.agy, "registry_version", return_value=None), \
                    patch.object(doctor.vibe, "inventory", side_effect=support.vibe_offer), \
                    patch.object(doctor.devin, "probe_session", side_effect=support.devin_probe_ok), \
                    patch.object(doctor.agy, "inventory", side_effect=support.agy_offer()), \
                    patch.object(adapters, "OPT_IN", adapters.PINNED_OPT_IN), \
                    redirect_stdout(io.StringIO()) as out:
                code = doctor.check()
            self.assertEqual(code, 0, out.getvalue())

    def test_exec_lane_handles_wait_rollover_midrun_401_refresh_and_wait_limit_fallback(self):
        # 1) wait_timed_out -> 401 (15m JWT expiry) refreshes to TOKEN_B -> wait_limit_exceeded -> get_run -> completed
        srv = FakeViktorServer(
            valid_tokens={TOKEN_A},
            wait_outcomes=[
                {"status": "in_progress", "wait_timed_out": True},
                "401",
                "wait_limit_exceeded",
                {"status": "completed"},
            ],
            heartbeat_count=1,
            progress_event={"progress": 1, "total": 2, "message": "Analyzing packet"},
        ).start()
        self.addCleanup(srv.stop)
        state = {"blob": _keychain_blob(srv.url, TOKEN_A)}

        def fake_security(*_a, **_kw):
            return subprocess.CompletedProcess(viktor.KEYCHAIN_CMD, 0, state["blob"], "")

        def fake_refresh(*, timeout=45.0):
            srv.valid_tokens.add(TOKEN_B)
            state["blob"] = _keychain_blob(srv.url, TOKEN_B)

        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(files, "ROOT", Path(tmp)), \
                patch.object(viktor.subprocess, "run", side_effect=fake_security), \
                patch.object(viktor, "refresh_oauth_native", side_effect=fake_refresh):
            payload_path = Path(tmp) / "payload.txt"
            payload_path.write_text("Review payload", encoding="utf-8")
            log_path = Path(tmp) / "harness.log"
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = viktor.exec_lane("smarter", payload_path, "idem-1", log_path,
                                      url=srv.url, wait_chunk_seconds=2, poll_interval=0.01)
        self.assertEqual(rc, 0, buf.getvalue())
        events = [json.loads(line) for line in buf.getvalue().splitlines() if line.strip()]
        reader = adapters.Reader("viktor", True)
        pane = view.Pane(tty=False)
        with tempfile.TemporaryDirectory() as atmp:
            meter = activity.Activity(Path(atmp), "viktor")
            rendered: list[str] = []
            for ev in events:
                reader.feed(ev)
                rendered.extend(pane.feed(ev))
                meter.observe(ev)
            rendered.extend(pane.flush())
            reader.finish()
            self.assertEqual(meter.data["run_id"], "run_123")
            self.assertGreaterEqual(meter.data["events"], 4)
            self.assertNotIn("MANIFEST_TAIL_TOKEN", json.dumps(meter.data))
        self.assertTrue(reader.completed)
        self.assertIsNone(reader.error)
        self.assertIn("RESULT_COMPLETE", reader.text)
        # Never calls create_thread twice even across mid-run 401 refresh!
        tools = [name for name, _, _ in srv.calls]
        self.assertEqual(tools.count("create_thread"), 1, tools)
        self.assertIn("get_run", tools)
        self.assertIn("get_run_result", tools)
        # No token leaked to stdout or harness.log.
        self.assertNotIn(TOKEN_A, buf.getvalue())
        self.assertNotIn(TOKEN_B, buf.getvalue())
        self.assertIn("· viktor run run_123 (smarter)", "\n".join(rendered))
        self.assertIn("· end completed", "\n".join(rendered))

    def test_exec_lane_reports_terminal_failure_and_artifacts_only_cleanly(self):
        for name, outcomes, result_payload, expect_fragment in (
            ("failed", [{"status": "failed", "error": {"message": "sandbox crashed"}}], {}, "sandbox crashed"),
            ("artifacts-only", [{"status": "completed"}], {"markdown": "", "artifacts": [{"name": "report.md"}]},
             "artifact file(s) only"),
            ("empty-markdown", [{"status": "completed"}], {"markdown": "   ", "artifacts": []},
             "no final markdown answer"),
        ):
            with self.subTest(name=name):
                srv = FakeViktorServer(wait_outcomes=outcomes, result_payload=result_payload).start()
                self.addCleanup(srv.stop)
                with tempfile.TemporaryDirectory() as tmp, self._patch_auth(srv.url):
                    payload_path = Path(tmp) / "payload.txt"
                    payload_path.write_text("Review payload", encoding="utf-8")
                    buf = io.StringIO()
                    with redirect_stdout(buf):
                        rc = viktor.exec_lane("faster", payload_path, f"idem-{name}",
                                              Path(tmp) / "harness.log", url=srv.url)
                self.assertEqual(rc, 1)
                reader = adapters.Reader("viktor", True)
                for line in buf.getvalue().splitlines():
                    reader.feed(json.loads(line))
                reader.finish()
                self.assertFalse(reader.completed)
                self.assertIsNotNone(reader.error)
                self.assertIn(expect_fragment, reader.error)

    def test_exec_lane_handles_real_nested_wait_shape_and_retries_get_run_result_502(self):
        fixture_ok = json.loads((REPO / "tests/fixtures/viktor-wait-completed.json").read_text(encoding="utf-8"))
        # 1) Embedded result.markdown in Viktor 1.30.0 nested wait_for_run response completes without extra fetch.
        srv_ok = FakeViktorServer(wait_outcomes=[fixture_ok]).start()
        self.addCleanup(srv_ok.stop)
        with tempfile.TemporaryDirectory() as tmp, self._patch_auth(srv_ok.url):
            payload_path = Path(tmp) / "payload.txt"
            payload_path.write_text("Review payload", encoding="utf-8")
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = viktor.exec_lane("smarter", payload_path, "idem-nested-ok",
                                      Path(tmp) / "harness.log", url=srv_ok.url)
        self.assertEqual(rc, 0, buf.getvalue())
        self.assertNotIn("get_run_result", [name for name, _, _ in srv_ok.calls])
        reader = adapters.Reader("viktor", True)
        for line in buf.getvalue().splitlines():
            reader.feed(json.loads(line))
        reader.finish()
        self.assertTrue(reader.completed)
        self.assertIn("RESULT_COMPLETE", reader.text)

        # 2) Completed wait without embedded markdown retries transient 502 on read-only get_run_result.
        completed_no_result = {"thread_id": fixture_ok["thread_id"], "run": fixture_ok["run"]}
        srv_retry = FakeViktorServer(
            wait_outcomes=[completed_no_result],
            result_payload=fixture_ok["result"],
            result_fail_once_status=502,
        ).start()
        self.addCleanup(srv_retry.stop)
        with tempfile.TemporaryDirectory() as tmp, self._patch_auth(srv_retry.url), \
                patch.object(viktor.time, "sleep"):
            payload_path = Path(tmp) / "payload.txt"
            payload_path.write_text("Review payload", encoding="utf-8")
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = viktor.exec_lane("smarter", payload_path, "idem-result-502",
                                      Path(tmp) / "harness.log", url=srv_retry.url)
        self.assertEqual(rc, 0, buf.getvalue())
        tools = [name for name, _, _ in srv_retry.calls]
        self.assertEqual(tools.count("get_run_result"), 2, tools)
        self.assertEqual(tools.count("create_thread"), 1, tools)

    def test_stub_markdown_never_retries_turn_or_reads_messages_and_settles_invalid(self):
        fixture_stub = json.loads((REPO / "tests/fixtures/viktor-wait-stub.json").read_text(encoding="utf-8"))
        srv = FakeViktorServer(wait_outcomes=[fixture_stub]).start()
        self.addCleanup(srv.stop)
        with tempfile.TemporaryDirectory() as tmp, self._patch_auth(srv.url):
            base = _stage_packet(Path(tmp) / "stub-base")
            contract = validate.preflight(base)
            payload_path = Path(tmp) / "payload.txt"
            payload_path.write_text("Review payload", encoding="utf-8")
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = viktor.exec_lane("smarter", payload_path, "idem-stub",
                                      Path(tmp) / "harness.log", url=srv.url)
        self.assertEqual(rc, 0, buf.getvalue())
        tools = [name for name, _, _ in srv.calls]
        self.assertNotIn("send_message", tools)
        self.assertNotIn("list_messages", tools)
        self.assertEqual(tools.count("create_thread"), 1)
        reader = adapters.Reader("viktor", True)
        for line in buf.getvalue().splitlines():
            reader.feed(json.loads(line))
        reader.finish()
        self.assertTrue(reader.completed)
        self.assertEqual(reader.text, "See final message (full review printed there).")
        status, reason = settlement.decide(reader, settlement.Outcome(code=0), contract, "fallback")
        self.assertEqual(status, "invalid")
        self.assertIn("RESULT_COMPLETE", reason)
        self.assertIn("VERDICT", reason)
        self.assertIn("PROOF", reason)

    def test_sigterm_interrupts_wait_and_calls_cancel_run_remotely(self):
        hold = threading.Event()
        entered = threading.Event()
        srv = FakeViktorServer(hold_wait_event=hold, wait_entered=entered).start()
        self.addCleanup(srv.stop)
        self.addCleanup(hold.set)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            payload_path = root / "payload.txt"
            payload_path.write_text("Review payload", encoding="utf-8")
            log_path = root / "harness.log"
            # Run a real subprocess executing viktor.exec_lane against the local fake server.
            # Return a fresh token for create_thread/wait_for_run and a near-expiry (30s left)
            # token on later reads so we also verify cancel_run uses margin=0.0 without refreshing.
            fresh_blob = _keychain_blob(srv.url, TOKEN_A, expires_at=(time.time() + 600) * 1000)
            short_blob = _keychain_blob(srv.url, TOKEN_A, expires_at=(time.time() + 30) * 1000)
            bootstrap = "\n".join([
                "import subprocess, sys",
                "from pathlib import Path",
                f"sys.path.insert(0, {str(REPO)!r})",
                "from xcheck import viktor",
                f"blobs = [{fresh_blob!r}, {fresh_blob!r}, {short_blob!r}]",
                "idx = [0]",
                "def fake_sec(*a, **kw):",
                "    b = blobs[min(idx[0], len(blobs) - 1)]",
                "    idx[0] += 1",
                "    return subprocess.CompletedProcess(viktor.KEYCHAIN_CMD, 0, b, '')",
                "viktor.subprocess.run = fake_sec",
                "viktor.refresh_oauth_native = lambda **kw: (_ for _ in ()).throw(AssertionError('cancel must not refresh'))",
                f"raise SystemExit(viktor.exec_lane('smarter', Path({str(payload_path)!r}), 'idem-sig', Path({str(log_path)!r}), url={srv.url!r}))",
            ])
            proc = subprocess.Popen(
                [sys.executable, "-I", "-c", bootstrap],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                env={**os.environ, "XCHECK_ROOT": str(root)},
                start_new_session=True,
            )
            try:
                self.assertTrue(entered.wait(timeout=10.0), "exec_lane did not reach wait_for_run")
                t0 = time.monotonic()
                proc.send_signal(signal.SIGTERM)
                stdout, stderr = proc.communicate(timeout=10.0)
                elapsed = time.monotonic() - t0
            finally:
                hold.set()
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=5)
            self.assertLess(elapsed, 6.0, "SIGTERM must interrupt SSE read and cancel promptly")
            self.assertEqual(proc.returncode, 128 + signal.SIGTERM, stderr)
            self.assertEqual(srv.cancelled_runs, ["run_123"])
            events = [json.loads(line) for line in stdout.splitlines() if line.strip()]
            self.assertEqual(events[-1]["type"], "viktor.cancelled")
            self.assertTrue(events[-1]["remote_cancelled"])

    def test_end_to_end_lane_runner_and_blind_delivery_with_viktor(self):
        srv = FakeViktorServer().start()
        self.addCleanup(srv.stop)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            base = _stage_packet(root / "viktor-blind-run")
            contract = validate.preflight(base)
            shutil_src = base / ".packet"
            shutil_src.mkdir()
            for fname in ("PACKET.md", "PROMPT.md"):
                (shutil_src / fname).write_text((base / fname).read_text(encoding="utf-8"), encoding="utf-8")
            (shutil_src / "evidence").mkdir()
            for p in (base / "evidence").rglob("*"):
                if p.is_file():
                    dst = shutil_src / p.relative_to(base)
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    dst.write_bytes(p.read_bytes())

            v_lane = Lane("viktor", "smarter")
            other_lane = Lane("codex", "gpt-6.2-sol", "high")
            r = files.Run(
                base=base,
                lanes={v_lane.name: v_lane, other_lane.name: other_lane},
                contract=contract,
                web=False, idle=0, cap=60, mode="headless", orch="claude",
                started=files.now(), panes={}, herdr={}, capacity=True,
                forced=[], epoch=time.time(), roster_free=[], roster_default=[other_lane.name],
                blind=True,
            )
            for name in r.lanes:
                d = r.lane_dir(name)
                d.mkdir(parents=True)
                (d / "message.txt").write_text(run._message(False, r.lanes[name].kind, blind=True), encoding="utf-8")
            blind.create_key(base, r.lanes)
            r.save()

            # Pre-settle the sibling codex lane as done so we test multi-lane blind materialization + reveal.
            codex_reader = adapters.Reader("codex", False)
            codex_reader.completed = True
            codex_reader.text = "### 1) VERDICT\nOther peer review.\n\nPROOF: MANIFEST_TAIL_TOKEN: tok-viktor\nRESULT_COMPLETE"
            settlement.publish(r, other_lane.name, codex_reader, settlement.Outcome(started=time.time(), code=0))

            # Build a real Launch for viktor pointing exec_lane at our local fake server.
            real_launch = viktor.launch

            def patched_launch(ln, work, message, log, web, **kw):
                spec = real_launch(ln, work, message, log, web, **kw)
                payload_arg = spec.argv[spec.argv.index("--payload") + 1]
                idem_arg = spec.argv[spec.argv.index("--idempotency-key") + 1]
                log_arg = spec.argv[spec.argv.index("--log") + 1]
                bootstrap = (
                    "import subprocess, sys; from pathlib import Path; "
                    f"sys.path.insert(0, {str(REPO)!r}); "
                    "from xcheck import viktor; "
                    f"blob = {json.dumps(_keychain_blob(srv.url, TOKEN_A))}; "
                    "viktor.subprocess.run = lambda *a, **kw: subprocess.CompletedProcess(viktor.KEYCHAIN_CMD, 0, blob, ''); "
                    f"raise SystemExit(viktor.exec_lane({ln.model!r}, Path({payload_arg!r}), {idem_arg!r}, "
                    f"Path({log_arg!r}), url={srv.url!r}))"
                )
                return Launch([sys.executable, "-I", "-c", bootstrap], None, env_set=spec.env_set, kind="viktor")

            with patch.object(files, "ROOT", root), \
                    patch.object(lane, "ROOT", root), \
                    patch.object(viktor, "MCP_URL", srv.url), \
                    self._patch_auth(srv.url), \
                    patch.object(viktor, "launch", side_effect=patched_launch):
                rc = lane.run_lane(base, v_lane.name)

            self.assertEqual(rc, 0)
            exit_rec = json.loads((r.lane_dir(v_lane.name) / "exit.json").read_text(encoding="utf-8"))
            self.assertEqual(exit_rec["status"], "done", exit_rec)
            # Confirm the staged packet reached Viktor with exact relative paths and proof token.
            create_args = next(args for name, args, _ in srv.calls if name == "create_thread")
            self.assertEqual(create_args["speed"], "smarter")
            self.assertIn("=== FILE: evidence/src/app.py ===", create_args["message"])
            self.assertIn("MANIFEST_TAIL_TOKEN: tok-viktor", create_args["message"])

            # Publish blind bundle and verify reveal attributes viktor-smarter cleanly.
            run.publish_status(r, all_settled=True)
            manifest = json.loads((base / "blind" / "MANIFEST.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["answered_count"], 2)
            revealed = json.loads(blind.reveal(r, as_json=True))
            lanes_by_name = {m["lane"]: m for m in revealed["mapping"]}
            self.assertIn("viktor-smarter", lanes_by_name)
            self.assertEqual(lanes_by_name["viktor-smarter"]["family"], "viktor-smarter")
            self.assertEqual(lanes_by_name["viktor-smarter"]["status"], "done")


if __name__ == "__main__":
    unittest.main()
