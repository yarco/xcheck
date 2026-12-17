"""The run's on-disk contract: BASE layout, run.json, atomic writes."""

from __future__ import annotations

import datetime as dt
import fcntl
import hashlib
import json
import os
import signal
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from .types import Lane
from .validate import Contract

# Runs, pool locks and liveness files live here; tests point it elsewhere so
# they never contend with a real run for a quota pool.
ROOT = Path(os.environ.get("XCHECK_ROOT", "/tmp/agent-offload"))

STOP_SIGNALS = {signal.SIGTERM, signal.SIGINT, signal.SIGHUP, signal.SIGALRM}


@contextmanager
def defer_stop():
    """Defer cancellation until spawn ownership or cleanup is established."""
    previous = signal.pthread_sigmask(signal.SIG_BLOCK, STOP_SIGNALS)
    try:
        yield previous
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, previous)


def workspace(lane: Lane, base: Path) -> Path:
    """Run-scoped workspace with a safe opaque path, independent of BASE spelling."""
    identity = hashlib.sha256(os.fsencode(os.path.realpath(base))).hexdigest()
    return Path(os.path.realpath(ROOT)) / ".lanes" / identity / lane.pool / lane.name


def atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


def signal_group(pgid: int, sig: int) -> bool:
    """Signal a lane's process group; False if nothing was left to signal.

    macOS `killpg` returns EPERM, not ESRCH, when the group's leader has exited
    but is not yet reaped, and when any member of the group cannot be signalled
    (a sandboxed helper). Neither may crash the runner: fall back to the leader.
    """
    try:
        os.killpg(pgid, sig)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        try:
            os.kill(pgid, sig)
            return True
        except (ProcessLookupError, PermissionError):
            return False


def end_group(pgid: int, *, reap=None) -> bool:
    """End every process in a lane's group: TERM, up to 3 s grace, then KILL.
    False if the group was already empty."""
    if not signal_group(pgid, signal.SIGTERM):
        return False
    for _ in range(30):
        time.sleep(0.1)
        if reap is not None:
            reap()  # a direct child zombie must not masquerade as a live group
        if not signal_group(pgid, 0):
            return True
    signal_group(pgid, signal.SIGKILL)
    return True


def hold_life(path: Path, *, wait: bool = False):
    """Hold an exclusive lock on `path` for this process's lifetime. Liveness of
    the holder is then `is_alive(path)`: the kernel drops the lock on exit,
    crash included, so there is no PID to reuse and no process table to read
    (which a sandboxed orchestrator may not be allowed to do)."""
    fh = open(path, "a+")
    try:
        # The initial runner waits out a brief observer/recovery lock, then
        # checks exit.json. Recovery and cancellation must remain nonblocking.
        fcntl.flock(fh, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
    except BaseException:
        fh.close()
        raise
    return fh


def is_alive(path: Path) -> bool | None:
    """True while the holder lives, False after it exited, None if it never started."""
    if not path.exists():
        return None
    with open(path, "a+") as fh:
        try:
            fcntl.flock(fh, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        return False


def now(t: float | None = None) -> str:
    return dt.datetime.fromtimestamp(time.time() if t is None else t, dt.timezone.utc) \
        .strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass
class Run:
    """BASE/run.json: everything a lane runner or a later `wait` needs."""

    base: Path
    lanes: dict[str, Lane]       # selected lanes, by name
    contract: Contract
    web: bool
    idle: int                    # 0 = no silence limit
    cap: int | None
    mode: str                    # headless | herdr
    orch: str
    started: str
    panes: dict[str, str]        # herdr: lane → pane id (only panes this run created)
    herdr: dict                  # herdr: caller pane; {} when headless
    capacity: bool = True        # each lane probes its pool before spending
    forced: list = None          # lanes launched past a capacity refusal
    epoch: float = 0.0           # lower bound for this run's native-session creation time
    accounts: dict = None        # Zen lane → {"name", "store"}: its OpenCode account, fixed at launch
    workspaces: dict = None      # actual paths, retained for settled records from earlier layouts

    roster_free: list[str] = field(default_factory=list)
    roster_default: list[str] | None = None
    blind: bool = False
    herdr_fallback: str = ""

    def lane(self, name: str) -> Lane:
        return self.lanes[name]

    def lane_dir(self, name: str) -> Path:
        return self.base / "lanes" / name

    def result_path(self, name: str, *, draft: bool = False) -> Path:
        """Canonical path for this lane's captured answer or diagnostic draft."""
        if self.blind:
            return self.lane_dir(name) / ("draft.md" if draft else "answer.md")
        return self.base / f"RESULT-{name}.md"

    def store(self, name: str) -> Path | None:
        """The OpenCode store this lane spends from; None: the native default."""
        account = (self.accounts or {}).get(name)
        return Path(account["store"]) if account else None

    def workspace(self, name: str) -> Path:
        if self.workspaces is not None and name in self.workspaces:
            return Path(self.workspaces[name])
        return workspace(self.lane(name), self.base)

    def save(self) -> None:
        payload = {
            "lanes": {n: l.to_json() for n, l in self.lanes.items()},
            "contract": vars(self.contract),
            "web": self.web, "idle": self.idle, "cap": self.cap, "mode": self.mode,
            "orch": self.orch, "started": self.started, "panes": self.panes,
            "herdr": self.herdr, "capacity": self.capacity,
            "forced": self.forced or [], "epoch": self.epoch, "accounts": self.accounts or {},
            "workspaces": {n: str(self.workspace(n)) for n in self.lanes},
            "roster_free": self.roster_free,
            "blind": self.blind,
        }
        if self.roster_default is not None:
            payload["roster_default"] = self.roster_default
        if self.herdr_fallback:
            payload["herdr_fallback"] = self.herdr_fallback
        atomic_write(self.base / "run.json", json.dumps(payload, indent=2))

    @classmethod
    def load(cls, base: Path) -> "Run":
        d = json.loads((base / "run.json").read_text(encoding="utf-8"))
        saved_default = d.get("roster_default")
        return cls(
            base=base,
            lanes={n: Lane.from_json(v) for n, v in d["lanes"].items()},
            contract=Contract(**d["contract"]),
            web=d["web"], idle=d["idle"], cap=d["cap"], mode=d["mode"],
            orch=d["orch"], started=d["started"], panes=d.get("panes", {}),
            herdr=d.get("herdr", {}), capacity=d.get("capacity", True),
            forced=d.get("forced", []), epoch=d.get("epoch", 0.0), accounts=d.get("accounts", {}),
            roster_free=d.get("roster_free", []),
            roster_default=saved_default if isinstance(saved_default, list) else None,
            blind=bool(d.get("blind", False)),
            herdr_fallback=str(d.get("herdr_fallback") or ""),
            workspaces=d.get("workspaces", {
                n: str(Path(os.path.realpath(ROOT)) / ".lanes" / Lane.from_json(v).pool / n)
                for n, v in d["lanes"].items()
            }),
        )
