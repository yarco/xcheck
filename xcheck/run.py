"""The supervisor: preflight, fan-out (headless or Herdr), wait, status.

Token discipline: supervision is local and invokes no model. Hold one host
wait/background job until completion. A bounded wait is for an explicit status
request, never a recipe for repeated master-model turns.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from contextlib import ExitStack
from pathlib import Path

from . import adapters, blind as blind_mod, capacity, debate_packet, herdr, settlement, validate
from .files import ROOT, Run, atomic_write, end_group, hold_life, is_alive, now
BIN = Path(__file__).resolve().parent.parent / "bin" / "xcheck"
STILL_RUNNING = 3
POLL = 0.2  # seconds between local file/lock checks; no model is involved
ADMIT_WAIT = 5.0  # bounded launch-time window to surface fast default-roster admission failures
REVIEW_ALERT_AFTER = 3600  # owner-requested diagnostic warning, never a termination limit

_DELIVER_ENDING = (
    "Keep the final PROOF and completion marker on two separate plain lines, "
    "with no Markdown fences, headings or commentary between or after them. "
    "Copy the proof target's last non-empty line exactly, including any leading punctuation. "
    "The ending is:\nPROOF: <the exact last non-empty line of the proof target>\nRESULT_COMPLETE\n"
    "If you cannot do the task, use RESULT_INVALID instead, as PROMPT.md specifies."
)

DELIVER = (
    "Print your complete answer as your final message after all tools; the harness saves it. "
    + _DELIVER_ENDING
)

VIKTOR_DELIVER = (
    "Deliver your entire review verbatim in the markdown body of your Viktor final response / "
    "result-submission tool call — that call ends the run immediately and is the only output "
    "the harness receives (there is no subsequent assistant message after it). Even if "
    "PROMPT.md says 'final assistant message after all tools', put the complete review "
    "directly in that final markdown response, never a stub or pointer such as 'See final "
    "message', and never only in a downloadable artifact file. "
    + _DELIVER_ENDING
)

MESSAGE = (
    "You are one reviewer in a multi-model review that the owner of these files "
    "convened. This directory holds copies of the owner's own files, staged for you "
    "by the review harness. Read ./PACKET.md for the task, then ./PROMPT.md for the "
    "answer schema; where they disagree about output format, PROMPT.md decides. Work "
    "from the files in this directory; {tool_scope} Prefer relative paths such as ./evidence/; if a tool "
    "requires an absolute path, use the exact working directory, not a reconstructed path. "
    "{tools} Do not send messages, "
    "change external records, or perform other external actions. {deliver}{web} "
    "For a code review, use the supplied host validation evidence. Do not repeatedly "
    "rerun the full test suite or repair an execution environment. Run a targeted "
    "check only when needed to decide a concrete finding; if your sandbox or missing "
    "dependencies block it, report that limitation and continue the review. Do not "
    "change the staged code. Finish after the requested findings are supported. "
    "Nobody will answer questions "
    "mid-review. If you read them and still think something is wrong, say so plainly "
    "and stop.\n"
)

SHELL_SCOPE = (  # harnesses with Bash; workspace scope is an instruction
    "Bash and other tools are available for checks, including disposable writes "
    "inside this workspace. Do not change PACKET.md, PROMPT.md, evidence/, or "
    "files outside this workspace."
)


class RunError(Exception):
    pass


# ------------------------------------------------------------------ run


def start(base: Path, lanes: list[adapters.Lane], mode: str, orch: str, web: bool,
          idle: int | None, cap: int | None, force_lanes: set[str], skip_capacity: bool, *,
          roster_free: list[str] | None = None, roster_default: list[str] | None = None,
          blind: bool | None = None) -> int:
    base = base.resolve()
    if not base.is_relative_to(ROOT.resolve()):
        raise RunError(f"BASE must live under {ROOT} (got {base}); stage it as {ROOT}/<slug>")
    if not lanes:
        raise RunError("select at least one peer lane")
    if (cap is not None and cap <= 0) or (idle is not None and idle <= 0):
        raise RunError("--cap and --idle must be positive seconds")
    unknown = force_lanes - {lane.name for lane in lanes}
    if unknown:
        raise RunError(f"--force-lane names unselected lanes: {', '.join(sorted(unknown))}")
    if (base / ".launched").exists():
        raise RunError(f"{base} was already launched; use `xcheck wait` or a fresh BASE")
    validate.preflight(base)
    _emit_neutrality_warnings(base / "PACKET.md")
    names = [l.name for l in lanes]
    if len(set(names)) != len(names):
        raise RunError(f"duplicate lanes: {names}")
    if orch in {l.kind for l in lanes}:
        raise RunError(f"a {orch} orchestrator must not launch a {orch} peer")
    try:
        assigned = adapters.assign_accounts(lanes)
    except ValueError as e:
        raise RunError(str(e)) from None

    requested_mode = mode
    ctx, refusal = herdr.resolve_caller(len(lanes)) if mode in ("auto", "herdr") else (None, "")
    if mode == "herdr" and ctx is None:
        raise RunError(f"Herdr placement unavailable: {refusal}")
    if orch == "grok" and ctx is None:
        # Grok's sandbox covers its whole process tree; headless lanes would
        # inherit it. Herdr panes are spawned by the Herdr server, outside it.
        # Auto mode has already asked for a pane. When that placement fails,
        # name the observed blocker instead of leaving only the sandbox line.
        detail = f"; Herdr placement unavailable: {refusal}" if refusal else ""
        raise RunError("a Grok orchestrator must use Herdr mode (headless lanes would run in its sandbox)" + detail)
    herdr_fallback = refusal if (requested_mode == "auto" and ctx is None and refusal) else ""
    mode = "herdr" if ctx else "headless"
    try:
        (base / ".launched").mkdir()
    except FileExistsError:
        raise RunError(f"{base} was already launched; use `xcheck wait` or a fresh BASE")
    idle = idle or 0  # zero: no silence limit

    is_blind = (len(lanes) >= 2) if blind is None else (bool(blind) and len(lanes) >= 2)
    try:
        snapshot = base / ".packet"
        snapshot.mkdir()
        for f in ("PACKET.md", "PROMPT.md"):
            shutil.copy2(base / f, snapshot / f, follow_symlinks=False)
        if (base / "evidence").exists():
            shutil.copytree(base / "evidence", snapshot / "evidence", symlinks=True)
        # Validate the captured bytes that every lane will actually receive.
        contract = validate.preflight(snapshot, allow_runtime=False)
        if number := debate_packet.round_number(snapshot):
            if not is_blind:
                raise RunError("debate rounds require at least two lanes and blind delivery")
            debate_packet.read_exchange(snapshot, number)
    except BaseException:
        shutil.rmtree(base / ".packet", ignore_errors=True)
        (base / ".launched").rmdir()
        raise
    if roster_default is None:
        default_names = {l.name for l in adapters.DEFAULT_ROSTER}
        roster_default = [l.name for l in lanes if l.name in default_names]
    run = Run(base=base, lanes={l.name: l for l in lanes}, contract=contract,
              web=web, idle=idle, cap=cap, mode=mode, orch=orch, started=now(), panes={},
              herdr=ctx or {}, capacity=not skip_capacity, forced=sorted(force_lanes),
              epoch=time.time(), roster_free=roster_free or [], roster_default=roster_default,
              blind=is_blind, herdr_fallback=herdr_fallback,
              accounts={n: {"name": a, "store": str(adapters.OPENCODE_ACCOUNTS[a])} for n, a in assigned.items()})
    _alive = None
    try:
        for name in run.lanes:
            d = run.lane_dir(name)
            d.mkdir(parents=True)
            (d / "message.txt").write_text(_message(web, run.lanes[name].kind, blind=is_blind), encoding="utf-8")
        if is_blind:
            blind_mod.create_key(base, run.lanes)
        # run.json is the handoff to waiters. Custody must already be visible
        # or a waiter can take over before a single runner has been started.
        _alive = hold_life(base / "supervisor.alive")
        atomic_write(base / "supervisor.pid", str(os.getpid()))
        run.save()
    except BaseException:
        if _alive is not None:
            _alive.close()
            (base / "supervisor.alive").unlink(missing_ok=True)
            (base / "supervisor.pid").unlink(missing_ok=True)
        blind_mod.key_path(base).unlink(missing_ok=True)
        shutil.rmtree(base / "lanes", ignore_errors=True)
        shutil.rmtree(base / ".packet", ignore_errors=True)
        (base / ".launched").rmdir()  # nothing started: the BASE stays usable
        raise
    suffix = " [blind]" if run.blind else ""
    print(f"xcheck: {len(run.lanes)} lanes ({mode}{suffix}) → {', '.join(run.lanes)}", flush=True)
    if run.herdr_fallback:
        print(f"xcheck: HERDR FALLBACK TO HEADLESS — {run.herdr_fallback}", flush=True)
    if run.accounts and not run.blind:
        print("xcheck: OpenCode accounts → " + ", ".join(f"{n}: {a['name']}" for n, a in run.accounts.items()), flush=True)
    if run.capacity:
        # Before any lane holds a pool: an Agy account short on quota is rotated to one that covers
        # every selected Agy lane. Each lane still reads its own pool at admission.
        rotation = capacity.rotate_agy(run.lanes.values(), set(run.forced))
        if rotation:
            atomic_write(base / "agy-rotation.json", json.dumps(rotation, indent=2))
            print(f"xcheck: Agy below reserve ({'; '.join(rotation['trigger'].values())}); rotator exit "
                  f"{rotation['exit']}: {(rotation['output'] or ['no output'])[-1]}", flush=True)

    children: dict[str, subprocess.Popen] = {}
    if mode == "headless":
        for name in run.lanes:
            try:
                with open(run.lane_dir(name) / "view.log", "ab") as out:
                    children[name] = subprocess.Popen(_runner_argv(base, name), stdout=out,
                                                      stderr=subprocess.STDOUT, start_new_session=True)
            except OSError as error:
                # No child was created. This is known failure, unlike an
                # uncertain Herdr delivery; independent peers still launch.
                with hold_life(run.lane_dir(name) / "alive"):
                    _write_exit(run, name, "failed", f"could not start lane runner: {error}")
    else:
        def created(lane: str, pane: str) -> None:  # durable as soon as it exists
            run.panes[lane] = pane
            run.save()
        try:
            placement_warnings = herdr.place(
                ctx, list(run.lanes), str(base),
                lambda n: herdr.write_lane_launcher(run.lane_dir(n), _runner_argv(base, n), lane=run.lane(n)),
                created,
            ) or []
            for warn in placement_warnings:
                print(f"xcheck: herdr warning: {warn}", flush=True)
        except herdr.HerdrError as e:
            settle_placement_failure(run, e)
        for name in run.lanes:
            if name not in run.panes:
                with hold_life(run.lane_dir(name) / "alive"):
                    _write_exit(run, name, "failed", "Herdr placement failed before this lane started")
    return _wait(run, children)


def settle_placement_failure(run, exc: herdr.HerdrError) -> None:
    """Settle lanes whose panes exist but whose runner was definitely never submitted.

    Closes strictly unlaunched orphan panes (guarded by `close_unlaunched_orphan`,
    which requires an unlocked life lock and no `launched.json`/`exit.json`) and
    records `exit.json` as failed. An uncertain `pane run` outcome stays pending
    and is never closed — the pane id stays recorded in `run.panes` for diagnosis.
    """
    print(f"herdr placement failed: {exc}", flush=True)
    if isinstance(exc, herdr.HerdrPlacementError):
        for warn in getattr(exc, "warnings", ()):
            print(f"xcheck: herdr warning: {warn}", flush=True)
        unlaunched: list[str] = []
        if exc.launched is False and exc.lane not in unlaunched:
            unlaunched.append(exc.lane)
        for lane_name in getattr(exc, "unlaunched_lanes", ()):
            if lane_name not in unlaunched:
                unlaunched.append(lane_name)
        herdr_ctx = getattr(run, "herdr", None) or {}
        panes = getattr(run, "panes", None) or {}
        for lane_name in unlaunched:
            lane_dir = run.lane_dir(lane_name)
            pane = panes.get(lane_name)
            if pane:
                herdr.close_unlaunched_orphan(pane, lane_dir, herdr_ctx)
            with hold_life(lane_dir / "alive"):
                if not (lane_dir / "exit.json").exists():
                    _write_exit(run, lane_name, "failed",
                                f"Herdr placement failed before this lane started: {exc}")


VIKTOR_MESSAGE = (
    "You are one reviewer in a multi-model review that the owner of these files "
    "convened. Because you run in a remote cloud sandbox without access to the "
    "operator's local filesystem, the review harness has embedded verbatim copies "
    "of the owner's staged files below (PACKET.md, PROMPT.md, and every file under "
    "evidence/) with exact relative paths preserved. Read PACKET.md for the task, "
    "then PROMPT.md for the answer schema; where they disagree about output format, "
    "PROMPT.md decides (except the Viktor delivery rule below, which always governs "
    "how your answer is returned). Work strictly from the embedded files below; you "
    "may use your local sandbox (e.g., Python/shell) for disposable analysis of "
    "these files, but do NOT perform any external actions, send external messages/"
    "emails, post to Slack/Teams/Discord, update external records, or call workspace "
    "integrations (only return your review in this thread's final response). "
    "{deliver}{web} "
    "For a code review, use the supplied host validation evidence. Do not repeatedly "
    "rerun the full test suite or repair an execution environment. Run a targeted "
    "check only when needed to decide a concrete finding; if your sandbox or missing "
    "dependencies block it, report that limitation and continue the review. Finish "
    "after the requested findings are supported. Nobody will answer questions "
    "mid-review. If you read them and still think something is wrong, say so plainly "
    "and stop.\n"
)


def _message(web: bool, kind: str, *, blind: bool = False) -> str:
    if kind == "viktor":
        deliver = VIKTOR_DELIVER
        if blind:
            deliver = (
                "Do not identify which lane you are; do not sign or attribute your answer to "
                "a model, harness, or provider. " + deliver
            )
        return VIKTOR_MESSAGE.format(deliver=deliver, web=(
            " Search the web when it can settle a fact your answer depends on, and cite"
            " the URLs you relied on." if web else " Do not use web search, cloud browser, or web fetch tools."))
    if kind == "agentastic":
        web = False  # guest mode: packet-only even when the run allows other lanes to search
    shell = kind in ("grok", "opencode", "devin", "cline", "vibe")
    scope = SHELL_SCOPE if shell else (
        "use only tools that read (files, commands that change nothing"
        + (", web search" if web else "") + ").")
    deliver = DELIVER if shell else "Do not create, modify, or delete any file. " + DELIVER
    if blind:
        deliver = (
            "Do not identify which lane you are; do not sign or attribute your answer to "
            "a model, harness, or provider. " + deliver
        )
    tools = ("Use the read-only shell to inspect only the staged packet. No MCP or network tools."
             if kind == "agentastic" else "Connected MCP tools are available for this review. Use them when relevant.")
    return MESSAGE.format(deliver=deliver, tool_scope=scope, tools=tools, web=(
        " Search the web when it can settle a fact your answer depends on, and cite"
        " the URLs you relied on." if web else " Do not use web search or web fetch tools."))


def _is_default_lane(run: Run, name: str) -> bool:
    saved = getattr(run, "roster_default", None)
    if saved is not None:
        return name in saved
    default_names = {lane.name for lane in adapters.DEFAULT_ROSTER}
    return name in default_names


def _report_default_problems(run: Run, seen: set[str] | None = None, *, persist: bool = True) -> list[str]:
    """Immediately print any non-done exit on a default-roster lane once per run."""
    reported_file = run.base / ".reported-defaults.json"
    lock_fh = None
    if persist:
        try:
            lock_fh = open(run.base / ".reported-defaults.lock", "a+")
            fcntl.flock(lock_fh, fcntl.LOCK_EX)
        except OSError:
            if lock_fh is not None:
                lock_fh.close()
                lock_fh = None
    try:
        if persist:
            try:
                disk = set(json.loads(reported_file.read_text()))
            except (OSError, ValueError, TypeError):
                disk = set()
            reported = seen if seen is not None else set()
            reported.update(disk)
        else:
            reported = seen if seen is not None else set()
        newly_reported: list[str] = []
        changed = False
        for name in run.lanes:
            if name in reported or not _is_default_lane(run, name):
                continue
            p = _exit_path(run, name)
            if not p.exists():
                continue
            try:
                e = json.loads(p.read_text())
            except (OSError, ValueError):
                continue
            status = e.get("status", "failed")
            reported.add(name)
            changed = True
            if status != "done" and not (blind_mod.is_active(run) and blind_mod.is_answering_status(status)):
                reason = (e.get("reason") or "no reason recorded").replace("\n", " ")
                msg = f"xcheck: DEFAULT-ROSTER PROBLEM — {name} {status}: {reason}"
                print(msg, flush=True)
                newly_reported.append(msg)
        if persist and changed:
            try:
                atomic_write(reported_file, json.dumps(sorted(reported)))
            except OSError:
                pass
        return newly_reported
    finally:
        if lock_fh is not None:
            try:
                fcntl.flock(lock_fh, fcntl.LOCK_UN)
            finally:
                lock_fh.close()


def _unadmitted_default_lanes(run: Run) -> list[tuple[str, str | None]]:
    """Selected default-roster lanes still before spend/queue/exit, with their recorded phase."""
    pending: list[tuple[str, str | None]] = []
    for name in run.lanes:
        if not _is_default_lane(run, name):
            continue
        d = run.lane_dir(name)
        if (d / "exit.json").exists() or (d / "stream.jsonl").exists():
            continue
        try:
            if "waiting for pool" in (d / "view.log").read_text(errors="replace"):
                continue
        except OSError:
            pass
        try:
            pids = json.loads((d / "pids.json").read_text())
            if pids.get("harness"):
                continue
        except (OSError, ValueError):
            pass
        phase = None
        try:
            raw_phase = json.loads((d / "phase.json").read_text()).get("phase")
            if isinstance(raw_phase, str) and raw_phase:
                phase = raw_phase
        except (OSError, ValueError):
            pass
        if phase in ("running", "waiting_for_pool"):
            continue
        pending.append((name, phase))
    return pending


def _default_lanes_admitted(run: Run) -> bool:
    """True once every selected default-roster lane has passed pre-spend admission
    (either started its harness/stream, queued on an occupied pool, or wrote exit.json)."""
    return not _unadmitted_default_lanes(run)


def _emit_neutrality_warnings(packet_path: Path) -> None:
    try:
        text = packet_path.read_text(encoding="utf-8")
    except OSError:
        return
    warnings = validate.lint_packet_neutrality(text)
    for w in warnings[:5]:
        print(f"xcheck: preflight neutrality warning: {w}", flush=True)
    if len(warnings) > 5:
        print(f"xcheck: preflight neutrality warning: (+{len(warnings) - 5} more)", flush=True)


def detach(argv: list[str], base: Path, *, foreground: bool = False) -> int:
    """Only detached callers can return while preflight is still pending."""
    base = base.resolve()
    if not base.is_dir():
        raise RunError(f"{base} does not exist; stage PACKET.md, PROMPT.md and evidence/ there first")
    if (base / ".launched").exists():
        raise RunError(f"{base} was already launched; use `xcheck wait` or a fresh BASE")
    log = base / "supervisor.log"
    # A reused BASE already has run.json; only one this child writes proves a launch.
    reused = (base / "run.json").exists()
    offset = log.stat().st_size if log.exists() else 0
    with open(log, "ab") as out:
        p = subprocess.Popen([sys.executable, "-I", str(BIN), *argv], stdout=out, stderr=subprocess.STDOUT,
                             stdin=subprocess.DEVNULL, start_new_session=True)
    deadline = None if foreground else time.time() + 30
    while deadline is None or time.time() < deadline:
        code = p.poll()
        launched_here = not reused and (base / "run.json").is_file()
        if code is not None and (code != 0 or not launched_here or not (base / ".done").is_file()):
            with open(log, "rb") as f:
                f.seek(offset)
                sys.stderr.write(f.read().decode(errors="replace"))
            return code or 2
        if launched_here:
            _emit_neutrality_warnings(base / ".packet" / "PACKET.md")
            try:
                run = Run.load(base)
                if run.herdr_fallback:
                    print(f"xcheck: HERDR FALLBACK TO HEADLESS — {run.herdr_fallback}", flush=True)
                elif run.mode == "herdr":
                    print(f"xcheck: Herdr panes enabled ({len(run.lanes)} lanes)", flush=True)
                admit_deadline = time.time() + ADMIT_WAIT
                if deadline is not None:
                    admit_deadline = min(deadline, admit_deadline)
                while time.time() < admit_deadline and _unadmitted_default_lanes(run):
                    time.sleep(POLL)
                _report_default_problems(run)
                if pending := _unadmitted_default_lanes(run):
                    details = ", ".join(f"{name} ({phase})" if phase else name for name, phase in pending)
                    print(f"xcheck: default-roster admission still in progress ({details}); "
                          "xcheck wait will report any failure.", flush=True)
            except Exception:
                pass
            if (base / ".done").is_file():
                if not foreground:
                    print(render_status(Run.load(base)), flush=True)
                return 0
            print(f"xcheck: supervisor pid {p.pid} running.\n"
                  f"Retain one completion operation: xcheck wait --base {base}\n"
                  "If this host has no completion callback, disclose pending collection; do not schedule master polling.")
            return 0
        time.sleep(POLL)
    print(f"xcheck: supervisor pid {p.pid} alive; launch unconfirmed (preflight pending); see {log}")
    return 0


def _runner_argv(base: Path, name: str) -> list[str]:
    return [sys.executable, "-I", str(BIN), "lane", "--base", str(base), "--lane", name]


# ------------------------------------------------------------------ wait


def launched(base: Path) -> Run:
    """The run in BASE; refuses a BASE that `run` never launched."""
    if not (base / "run.json").is_file():
        raise RunError(f"{base} was never launched (no run.json); start it with `xcheck run`")
    return Run.load(base)


def wait(base: Path, timeout: int | None) -> int:
    if timeout is not None and timeout <= 0:
        raise RunError("--timeout must be positive seconds")
    base = base.resolve()
    run = launched(base)
    until = time.time() + timeout if timeout else None
    while True:
        _report_default_problems(run)
        if (base / ".done").exists():
            print(render_status(run), flush=True)
            return 0
        if not is_alive(base / "supervisor.alive"):
            try:  # the supervisor is gone without finishing: become it
                _alive = hold_life(base / "supervisor.alive")
            except BlockingIOError:
                pass  # another wait took over first; watch it instead
            else:
                return _wait(run, {}, until, persist_reports=True)
        if until and time.time() >= until:
            return _still_running(run)
        time.sleep(POLL)


def _still_running(run: Run) -> int:
    _report_default_problems(run)
    tail = (
        "Report any failed, skipped, timeout or interrupted row above now; its reason and stderr_tail "
        "are in lanes/<lane>/exit.json. Keep answering lanes blinded until reveal."
        if blind_mod.is_active(run)
        else "Report any failed or skipped row above now; its reason and stderr_tail are in lanes/<lane>/exit.json."
    )
    print(render_status(run) + "xcheck: still running; collection is pending. Retain one completion operation or "
          "collect on an explicit request; do not schedule another master turn. " + tail, flush=True)
    return STILL_RUNNING


def _wait(run: Run, children: dict[str, subprocess.Popen], until: float | None = None, *,
          persist_reports: bool = False) -> int:
    interrupted: list[str] = []

    def on_signal(signum, _frame):
        interrupted.append(signal.Signals(signum).name)

    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, on_signal)

    pending = set(run.lanes)
    reported_local: set[str] = set()
    epoch = getattr(run, "epoch", 0.0)
    warn_at = epoch + REVIEW_ALERT_AFTER if epoch > 0 else None
    warned = False
    while pending:
        for child in children.values():
            child.poll()  # reap completed direct children while other peers run
        if interrupted:
            break  # subscriber/supervisor interruption leaves owned reviewers running
        if until and time.time() >= until:
            return _still_running(run)
        for name in sorted(pending):
            if _exit_path(run, name).exists():
                pending.discard(name)
                continue
            alive = _runner_alive(run, name, children)
            if alive is False:
                _settle_dead_runner(run, name)
                if _exit_path(run, name).exists():
                    pending.discard(name)
            # Unknown startup remains pending; elapsed time cannot prove a failed launch.
        if persist_reports:
            _report_default_problems(run)
        else:
            _report_default_problems(run, reported_local, persist=False)
        if pending:
            if not warned and warn_at is not None and time.time() >= warn_at:
                warned = True
                print("xcheck: review still pending after one hour; diagnostic warning, no automatic timeout.", flush=True)
                from . import activity
                for name in sorted(pending):
                    try:
                        print(activity.compact(activity.snapshot(run, name)), flush=True)
                    except Exception as error:
                        print(f"{name}: progress diagnostics unavailable ({type(error).__name__})", flush=True)
            time.sleep(POLL)
    if interrupted:
        status = publish_status(run, all_settled=False)
        print(status + f"xcheck: supervisor interrupted ({interrupted[0]}); "
              f"reattach with: xcheck wait --base {run.base}", flush=True)
        return 130
    status = publish_status(run, all_settled=True)
    (run.base / ".done").touch()
    print(status, flush=True)
    return 0


def _exit_path(run: Run, name: str) -> Path:
    return run.lane_dir(name) / "exit.json"


def _runner_alive(run: Run, name: str, children) -> bool | None:
    if name in children:
        return children[name].poll() is None
    return is_alive(run.lane_dir(name) / "alive")


def _pid_cmd(pid) -> str:
    """Command line of `pid`, or "" when it is gone or unreadable (a sandbox may
    forbid reading the process table; then nothing is killed on a guess)."""
    if not isinstance(pid, int):
        return ""
    try:
        return subprocess.run(["ps", "-p", str(pid), "-o", "command="],
                              capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def _settle_dead_runner(run: Run, name: str) -> bool:
    """The runner died without exit.json. Stop its orphaned harness, then keep
    whatever answer it had already published."""
    d = run.lane_dir(name)
    try:
        # Startup opens alive before flocking it. Do not mistake that interval
        # (or a cancellation reserving the lane) for a crash.
        with hold_life(d / "startup.lock"):
            lock = hold_life(d / "alive")
    except BlockingIOError:
        return False  # a runner or another recovery owns settlement
    with lock:
        _recover(run, name)
        return True


def _recover(run: Run, name: str) -> None:
    """The lane life lock protects recovery through terminal publication."""
    d = run.lane_dir(name)
    if _exit_path(run, name).exists():
        return  # the runner may have published between the liveness probes
    try:
        harness = json.loads((d / "pids.json").read_text()).get("harness")
    except (OSError, ValueError):
        harness = None
    note = "lane runner died without writing exit.json"
    cmd = _pid_cmd(harness)  # identity: every adapter argv names the lane dir or workspace
    if harness and any(re.search(re.escape(str(p)) + r"(?=[/\s'\"]|$)", cmd) for p in (d, run.workspace(name))):
        if end_group(harness):
            note += "; its harness was still running and was stopped"
    elif harness:
        note += "; harness identity unverified (exited or process table unreadable)"
    # Only a natively completed turn in the saved stream is an answer; a
    # complete-looking RESULT file or draft is not.
    reader = adapters.Reader.replay(run.lane(name).kind, d / "stream.jsonl", run.web, run.lane(name).model)
    settlement.publish(run, name, reader, settlement.recorded_stop(d), context=note)


def cancel(run: Run, name: str | None, reason: str) -> int:
    if not reason.strip():
        raise ValueError('--reason is required')
    names = [name] if name else list(run.lanes)
    if any(n not in run.lanes for n in names):
        raise ValueError('unknown lane')
    targets, unstarted, dead = [], [], []
    for selected in names:
        d = run.lane_dir(selected)
        if (d / 'exit.json').exists():
            print(f'xcheck: {selected} already ended')
            continue
        if is_alive(d / 'alive') is False:  # its lock was released: the runner is gone
            dead.append(selected)
            continue
        try:
            pid = json.loads((d / 'pids.json').read_text())['runner']
        except (OSError, ValueError, KeyError):
            unstarted.append(selected)
            continue
        cmd = _pid_cmd(pid)
        if not is_alive(d / 'alive') or not all(re.search(re.escape(value) + r"(?=[/\s'\"]|$)", cmd)
                                              for value in (str(run.base), selected)) or ' lane ' not in cmd:
            raise RunError(f'{selected}: runner identity unverified; cancellation not sent')
        targets.append((selected, d, pid))
    # Never create an alive file during validation: even an unlocked file
    # tells recovery a runner died. Reserve startup, then recheck every lane.
    with ExitStack() as guards:
        for selected in unstarted:
            d = run.lane_dir(selected)
            try:
                guards.enter_context(hold_life(d / 'startup.lock'))
            except BlockingIOError:
                raise RunError(f'{selected}: runner is starting; cancellation not sent') from None
            if is_alive(d / 'alive') is not None:
                raise RunError(f'{selected}: runner is starting; cancellation not sent')
        for selected in unstarted:
            with hold_life(run.lane_dir(selected) / 'alive'):
                _write_exit(run, selected, 'interrupted', f'cancelled: {reason.strip()}; no runner had started')
            print(f'xcheck: {selected} settled; no runner had started')
    for selected, d, pid in targets:
        atomic_write(d / 'cancel.json', json.dumps(dict(reason=reason.strip(), at=now())))
    for selected, d, pid in targets:
        _signal(pid, signal.SIGTERM)
        print(f'xcheck: cancellation sent to {selected}')
    for selected in dead:
        if _settle_dead_runner(run, selected):
            print(f'xcheck: {selected} settled; its runner had already exited')
        else:
            print(f'xcheck: {selected} recovery pending; lane custody is busy; retain xcheck wait')
    return 0


def _signal(pid, sig: int) -> None:
    if isinstance(pid, int):
        try:
            os.kill(pid, sig)
        except (ProcessLookupError, PermissionError):
            pass


def _write_exit(run: Run, name: str, status: str, reason: str) -> None:
    settlement.publish(run, name, adapters.Reader(run.lane(name).kind, run.web),
                       settlement.Outcome(status=status, reason=reason))


# ------------------------------------------------------------------ status


def status_rows(run: Run) -> list[dict]:
    rows = []
    for name in run.lanes:
        try:
            e = json.loads(_exit_path(run, name).read_text())
        except (OSError, ValueError):
            e = {"status": "running", "reason": "no exit.json yet"}
        account = (run.accounts or {}).get(name)
        rows.append({"lane": name, **({"account": account["name"]} if account else {}), **e})
    return rows


def render_named_status(run: Run, rows: list[dict] | None = None) -> str:
    """Read-only named status projection."""
    rows = status_rows(run) if rows is None else rows
    lines = [f"# xcheck status — {run.base}", "",
             f"- mode `{run.mode}` · orchestrator `{run.orch}` · started {run.started}", "",
             "| lane | status | seconds | note |", "|---|---|---|---|"]
    for r in rows:
        note = (r.get("reason") or "").replace("|", "\\|").replace("\n", " ")
        lane = f"{r['lane']} ({r['account']})" if r.get("account") else r["lane"]
        lines.append(f"| {lane} | {r['status']} | {r.get('seconds', '')} | {note} |")
    return "\n".join(lines) + "\n"


def render_status(run: Run, rows: list[dict] | None = None) -> str:
    """Read-only projection. Observers never publish stale shared snapshots."""
    if rows is None and blind_mod.is_active(run):
        return blind_mod.render_status(run)
    return render_named_status(run, rows)


def status_json(run: Run) -> str:
    """Read-only JSON status projection (blinded while unrevealed)."""
    if blind_mod.is_active(run):
        settled = all(_exit_path(run, name).exists() for name in run.lanes)
        payload, _ = blind_mod.build_status_artifacts(run, settled=settled)
        return json.dumps(payload, indent=2)
    return json.dumps(
        {"base": str(run.base), "mode": run.mode, "orch": run.orch, "started": run.started,
         "contract": vars(run.contract), "lanes": status_rows(run)},
        indent=2,
    )


def publish_status(run: Run, *, all_settled: bool | None = None) -> str:
    """Only the supervisor holding supervisor.alive publishes shared summaries."""
    if run.blind:
        settled = all_settled if all_settled is not None else all(_exit_path(run, name).exists() for name in run.lanes)
        manifest = blind_mod.materialize(run) if settled else None
        payload, text = blind_mod.build_status_artifacts(run, settled=settled, manifest=manifest)
        atomic_write(run.base / "STATUS.json", json.dumps(payload, indent=2))
        atomic_write(run.base / "STATUS.md", text)
        return text
    rows = status_rows(run)
    text = render_named_status(run, rows)
    atomic_write(run.base / "STATUS.json", json.dumps(
        {"base": str(run.base), "mode": run.mode, "orch": run.orch, "started": run.started,
         "contract": vars(run.contract), "lanes": rows}, indent=2))
    atomic_write(run.base / "STATUS.md", text)
    return text
