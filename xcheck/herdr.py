"""Herdr placement: readable N-aware panes running the ordinary lane runner.

A pane shows the lane runner's rendering of its stream (tool calls, errors, the
end of the turn). Completion is the lane's exit.json, never pane text. The
runner replaces the pane's shell (`exec /usr/bin/env -i ...`), and Herdr closes
a pane when its process exits, so each running pane closes itself when its lane
ends. Only strictly unlaunched orphan panes (unlocked, no `launched.json`, no
`exit.json`) may be closed by id after a Phase-1 placement failure.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
import re
import shlex
import subprocess
from pathlib import Path

from . import environment
from .files import atomic_write, hold_life

MIN_WIDTH, MIN_HEIGHT = 176, 14
MIN_TAB_WIDTH = 100
WALL_RATIO = 0.62  # existing (orchestrator) pane keeps 62%
SIDE_MAX_LANES = 3
MIN_SIDE_CELL_WIDTH = 66
MIN_GRID_CELL_WIDTH = 72
MIN_CELL_HEIGHT = 12
MAX_GRID_ROWS = 3
MAX_GRID_TABS = 4
CONTEXT_HELPER = Path.home() / ".agents" / "bin" / "herdr-caller-context"


@dataclass(frozen=True)
class LayoutPlan:
    kind: str  # "side_column" | "tab_grid" | "headless"
    rows: int
    cols: int
    cell_width: int = 0
    cell_height: int = 0
    reason: str = ""
    tabs: int = 1


class HerdrError(Exception):
    pass


class HerdrExecError(HerdrError):
    """Spawning the `herdr` CLI itself failed before any RPC could be sent."""


class HerdrTimeoutError(HerdrError):
    """The `herdr` CLI timed out; server-side delivery is uncertain."""


class HerdrPlacementError(HerdrError):
    """A lane's Herdr launch failed after one or more panes existed.

    `launched` is False when the runner for `lane` was definitely never
    submitted (a Phase-1 pane creation failure or an `OSError` before invoking
    `herdr`) and None when delivery is uncertain (`pane run` failed or timed
    out after — or during — submission). `unlaunched_lanes` names every lane
    with a created pane whose `pane run` was never attempted.
    """

    def __init__(self, lane: str, launched: bool | None, message: str, *,
                 unlaunched_lanes: tuple[str, ...] = (), warnings: tuple[str, ...] = ()):
        super().__init__(message)
        self.lane = lane
        self.launched = launched
        self.unlaunched_lanes = tuple(unlaunched_lanes)
        self.warnings = tuple(warnings)


def _best_single_tab_grid(n: int, width: int, height: int, *, tabs: int = 1) -> LayoutPlan | None:
    best: LayoutPlan | None = None
    best_key: tuple[float, int, int] | None = None
    for rows in range(1, min(MAX_GRID_ROWS, n) + 1):
        cols = (n + rows - 1) // rows
        cell_w = width // cols
        cell_h = height // rows
        if cell_w < MIN_GRID_CELL_WIDTH or cell_h < MIN_CELL_HEIGHT:
            continue
        score = min(cell_w / MIN_GRID_CELL_WIDTH, cell_h / MIN_CELL_HEIGHT)
        key = (score, -rows, cell_w * cell_h)
        if best_key is None or key > best_key:
            best_key = key
            best = LayoutPlan(
                "tab_grid", rows=rows, cols=cols, cell_width=cell_w, cell_height=cell_h, tabs=tabs,
            )
    return best


def plan_layout(n: int, width: int, height: int) -> LayoutPlan:
    """Choose a readable Herdr topology for `n` lanes in a `width x height` terminal.

    - 1..3 lanes stay in a right-hand side column beside the orchestrator when
      the window is wide enough (`>=176x14`) and side cells meet `>=66x12`.
    - Larger runs, narrow desktop windows (`>=100x14`), or wide-but-short
      terminals move into one or more dedicated Herdr tab grids (`<=3` rows per
      tab, cells `>=72x12`, up to `MAX_GRID_TABS` evenly balanced tabs),
      picking the fewest tabs and maximizing minimum normalized clearance.
    - Layouts too small to hold readable cells fall back cleanly to `headless`.
    """
    if n <= 0:
        return LayoutPlan("headless", 0, 0, reason="no lanes selected")
    if width < MIN_TAB_WIDTH or height < MIN_HEIGHT:
        return LayoutPlan(
            "headless", 0, 0,
            reason=f"layout is {width} by {height}; placement needs at least {MIN_TAB_WIDTH} by {MIN_HEIGHT}",
        )
    if n <= SIDE_MAX_LANES and width >= MIN_WIDTH:
        side_w = int(width * (1.0 - WALL_RATIO))
        cell_h = height // n
        if side_w >= MIN_SIDE_CELL_WIDTH and cell_h >= MIN_CELL_HEIGHT:
            return LayoutPlan("side_column", rows=n, cols=1, cell_width=side_w, cell_height=cell_h, tabs=1)

    for tabs in range(1, min(MAX_GRID_TABS, n) + 1):
        max_per_tab = (n + tabs - 1) // tabs
        best = _best_single_tab_grid(max_per_tab, width, height, tabs=tabs)
        if best is not None:
            return best
    return LayoutPlan(
        "headless", 0, 0,
        reason=(f"layout is {width} by {height}; cannot fit {n} readable panes "
                f"(need cells >= {MIN_GRID_CELL_WIDTH} by {MIN_CELL_HEIGHT} "
                f"in <= {MAX_GRID_ROWS} rows across <= {MAX_GRID_TABS} tabs)"),
    )


def _herdr(*args: str, ctx: dict, timeout: float = 15) -> dict:
    try:
        env = {**os.environ, "HERDR_SOCKET_PATH": ctx["socket"]}
        p = subprocess.run(["herdr", "--session", ctx["session"], *args],
                           env=env, capture_output=True, text=True, timeout=timeout)
    except OSError as e:
        raise HerdrExecError(f"herdr {' '.join(args[:2])}: {e}") from e
    except subprocess.TimeoutExpired as e:
        raise HerdrTimeoutError(f"herdr {' '.join(args[:2])}: {e}") from e
    if p.returncode != 0:
        raise HerdrError(f"herdr {' '.join(args[:2])}: {p.stderr.strip() or p.returncode}")
    try:
        response = json.loads(p.stdout or "{}")
        if not isinstance(response, dict) or not isinstance(response.get("result", {}), dict):
            raise ValueError("expected a JSON object result")
        return response.get("result", {})
    except ValueError as e:
        raise HerdrError(f"herdr {' '.join(args[:2])}: malformed JSON response") from e


def _pane_area(ctx: dict) -> tuple[int, int]:
    """Read live `(width, height)` for `ctx['pane']`, raising HerdrError on failure."""
    r = _herdr("pane", "layout", "--pane", ctx["pane"], ctx=ctx)
    try:
        area = r["layout"]["area"]
        width, height = area["width"], area["height"]
    except (KeyError, TypeError, AttributeError) as e:
        raise HerdrError("pane layout returned no area") from e
    if not isinstance(width, int) or isinstance(width, bool) or not isinstance(height, int) or isinstance(height, bool):
        raise HerdrError("pane layout returned no area")
    return width, height


def verify_live_binding(ctx: dict) -> dict:
    """Re-verify the caller's live `pane_id` and `terminal_id` immediately before placement."""
    expected_pane = ctx.get("pane")
    expected_term = ctx.get("terminal_id")
    if not isinstance(expected_pane, str) or not expected_pane:
        raise HerdrError("caller binding missing pane id")
    if not isinstance(expected_term, str) or not expected_term:
        raise HerdrError("caller binding missing terminal_id")
    r = _herdr("pane", "get", expected_pane, ctx=ctx)
    pane = r.get("pane") if isinstance(r.get("pane"), dict) else r
    if not isinstance(pane, dict):
        raise HerdrError(f"pane {expected_pane} lookup returned unexpected shape")
    live_pane = pane.get("pane_id")
    live_term = pane.get("terminal_id")
    if live_pane != expected_pane or live_term != expected_term:
        raise HerdrError(
            f"caller pane binding drifted before placement "
            f"(expected pane={expected_pane!r} terminal_id={expected_term!r}, "
            f"got pane={live_pane!r} terminal_id={live_term!r})"
        )
    return pane


def caller(n_lanes: int = 1) -> dict | None:
    """Use the canonical verifier; never infer ownership from env or titles."""
    ctx, _reason = resolve_caller(n_lanes)
    return ctx


def resolve_placement(n_lanes: int = 1) -> tuple[dict | None, LayoutPlan | None, str]:
    """Return `(verified_ctx, layout_plan, refusal_reason)` with one observed cause on refusal."""
    try:
        out = subprocess.run([str(CONTEXT_HELPER)], stdin=subprocess.DEVNULL,
                             capture_output=True, text=True, timeout=30)
    except subprocess.TimeoutExpired:
        return None, None, "caller-context helper timed out"
    except OSError as e:
        return None, None, f"caller-context helper could not be run ({e})"
    try:
        verdict = json.loads(out.stdout)
    except json.JSONDecodeError:
        return None, None, "caller-context helper returned no verdict"
    if not isinstance(verdict, dict):
        return None, None, "caller-context helper returned no verdict"
    state = verdict.get("state")
    binding = verdict.get("binding") if isinstance(verdict.get("binding"), dict) else {}
    if out.returncode or state != "verified":
        detail = f"caller-context state {state or 'missing'}"
        reason = verdict.get("reason")
        if isinstance(reason, str) and reason:
            detail += f" ({reason})"
        return None, None, detail
    missing = [k for k in ("pane_id", "socket_path", "session", "terminal_id")
               if not (isinstance(binding.get(k), str) and binding[k])]
    if missing:
        return None, None, "verified binding missing " + ", ".join(missing)
    ctx = {
        "pane": binding["pane_id"],
        "socket": binding["socket_path"],
        "session": binding["session"],
        "terminal_id": binding["terminal_id"],
    }
    try:
        area = _herdr("pane", "layout", "--pane", ctx["pane"], ctx=ctx)["layout"]["area"]
        width, height = area["width"], area["height"]
    except HerdrError as e:
        return None, None, f"Herdr server unreadable ({e})"
    except (KeyError, TypeError, AttributeError):
        return None, None, "pane layout returned no area"
    if not isinstance(width, int) or isinstance(width, bool) or not isinstance(height, int) or isinstance(height, bool):
        return None, None, "pane layout returned no area"
    plan = plan_layout(max(1, n_lanes), width, height)
    if plan.kind == "headless":
        return None, plan, f"pane {ctx['pane']} {plan.reason}"
    return ctx, plan, ""


def resolve_caller(n_lanes: int = 1) -> tuple[dict | None, str]:
    """Return a verified placement context, or a refusal that names one cause.

    The helper's `verified` binding is the only caller identity. For a Grok
    orchestrator that binding is `GROK_SESSION_ID` matched to Herdr's grok
    agent record: the operator stated that session is a verified Herdr pane.
    A refusal reports the helper state, the missing binding field, the
    measured layout area, or the layout call's error — one of those, not a
    list of causes that were not observed.
    """
    ctx, _plan, reason = resolve_placement(n_lanes)
    return ctx, reason


def place(ctx: dict, lanes: list[str], cwd: str, command_for, created, *,
          plan: LayoutPlan | None = None) -> list[str]:
    """Create all panes first (`side_column` or `tab_grid`), then start every runner.

    Two-phase placement avoids `SIGWINCH` resize storms across already-running
    panes and keeps Phase-1 failures cleanly unlaunched. `created(lane, pane)`
    is called the moment each pane exists so no pane is ever lost. Returns any
    non-fatal cosmetic warnings (e.g. a rejected `pane rename`).
    """
    n = len(lanes)
    if not n:
        return []

    live_pane: dict = {}
    if ctx.get("terminal_id"):
        live_pane = verify_live_binding(ctx)
        if plan is None:
            width, height = _pane_area(ctx)
            plan = plan_layout(n, width, height)
            if plan.kind == "headless":
                raise HerdrError(f"pane {ctx['pane']} {plan.reason}")
    elif plan is None:
        plan = LayoutPlan("side_column", rows=n, cols=1)

    if plan.kind == "headless":
        raise HerdrError(plan.reason or f"layout cannot fit {n} readable panes")

    # Phase 1: create every pane before issuing any `pane run`.
    created_map: dict[str, str] = {}
    created_order: list[str] = []

    def record(lane: str, pane: str) -> None:
        created_map[lane] = pane
        created_order.append(lane)
        created(lane, pane)

    if plan.kind == "tab_grid":
        tabs = max(1, min(plan.tabs, n))
        base_per_tab, extra_tabs = divmod(n, tabs)
        tab_groups: list[list[str]] = []
        t_cursor = 0
        for t in range(tabs):
            count = base_per_tab + (1 if t < extra_tabs else 0)
            tab_groups.append(lanes[t_cursor:t_cursor + count])
            t_cursor += count

        workspace_id = live_pane.get("workspace_id")
        ws = workspace_id if isinstance(workspace_id, str) and workspace_id else None

        for tab_idx, tab_lanes in enumerate(tab_groups, start=1):
            t_n = len(tab_lanes)
            rows = max(1, min(plan.rows, t_n))
            base_cols, extra = divmod(t_n, rows)
            row_lanes: list[list[str]] = []
            cursor = 0
            for r in range(rows):
                count = base_cols + (1 if r < extra else 0)
                row_lanes.append(tab_lanes[cursor:cursor + count])
                cursor += count

            label = (f"xcheck ({tab_idx}/{tabs}: {t_n} lanes)" if tabs > 1
                     else f"xcheck ({t_n} lanes)")
            row_anchors: dict[int, str] = {}
            try:
                root = _create_tab(cwd, ctx, label=label, workspace_id=ws)
                row_anchors[0] = root
                record(row_lanes[0][0], root)
            except HerdrError as e:
                raise HerdrPlacementError(
                    row_lanes[0][0], False, f"tab creation failed for {row_lanes[0][0]}: {e}",
                    unlaunched_lanes=tuple(created_order),
                ) from e

            for k, row_idx in enumerate(reversed(range(1, rows)), start=1):
                lane = row_lanes[row_idx][0]
                try:
                    anchor = _split(root, "down", round((rows - k) / (rows - k + 1), 3), cwd, ctx)
                    row_anchors[row_idx] = anchor
                    record(lane, anchor)
                except HerdrError as e:
                    raise HerdrPlacementError(
                        lane, False, f"pane split failed for {lane}: {e}",
                        unlaunched_lanes=tuple(created_order),
                    ) from e

            for row_idx, r_lanes in enumerate(row_lanes):
                m = len(r_lanes)
                if m <= 1:
                    continue
                anchor = row_anchors[row_idx]
                for k, col_idx in enumerate(reversed(range(1, m)), start=1):
                    lane = r_lanes[col_idx]
                    try:
                        cell = _split(anchor, "right", round((m - k) / (m - k + 1), 3), cwd, ctx)
                        record(lane, cell)
                    except HerdrError as e:
                        raise HerdrPlacementError(
                            lane, False, f"pane split failed for {lane}: {e}",
                            unlaunched_lanes=tuple(created_order),
                        ) from e
    else:
        try:
            first = _split(ctx["pane"], "right", WALL_RATIO, cwd, ctx)
            record(lanes[0], first)
        except HerdrError as e:
            raise HerdrPlacementError(
                lanes[0], False, f"pane split failed for {lanes[0]}: {e}",
                unlaunched_lanes=tuple(created_order),
            ) from e
        # Each `split down` of the first pane inserts the new pane directly below
        # it, so create rows for the remaining lanes in reverse to read top-down.
        for k, lane in enumerate(reversed(lanes[1:]), start=1):
            try:
                pane = _split(first, "down", round((n - k) / (n - k + 1), 3), cwd, ctx)
                record(lane, pane)
            except HerdrError as e:
                raise HerdrPlacementError(
                    lane, False, f"pane split failed for {lane}: {e}",
                    unlaunched_lanes=tuple(created_order),
                ) from e

    # Phase 2: layout is stable — start runners in lane order (`pane run` BEFORE cosmetic rename).
    ordered_panes = [(lane, created_map[lane]) for lane in lanes]
    warnings: list[str] = []
    for idx, (lane, pane) in enumerate(ordered_panes):
        try:
            warn = _start(pane, lane, command_for, ctx)
        except HerdrPlacementError as e:
            unlaunched = tuple(l for l, _ in (ordered_panes[idx:] if e.launched is False else ordered_panes[idx + 1:]))
            raise HerdrPlacementError(
                e.lane, e.launched, str(e),
                unlaunched_lanes=unlaunched,
                warnings=tuple(warnings),
            ) from e
        if warn:
            warnings.append(warn)
    return warnings


def _start(pane: str, lane: str, command_for, ctx: dict) -> str | None:
    """Launch the runner via `pane run` first, then apply best-effort cosmetic `pane rename`."""
    try:
        _herdr("pane", "run", pane, "exec " + command_for(lane), ctx=ctx)
    except HerdrExecError as e:
        raise HerdrPlacementError(lane, False, f"pane run could not invoke herdr for {lane}: {e}") from e
    except HerdrError as e:
        raise HerdrPlacementError(lane, None, f"pane run failed for {lane} (delivery uncertain): {e}") from e
    try:
        _herdr("pane", "rename", pane, f"xcheck:{lane}", ctx=ctx)
    except HerdrError as e:
        return f"cosmetic pane rename failed for {lane} ({pane}): {e}"
    return None


def _split(target: str, direction: str, ratio: float, cwd: str, ctx: dict) -> str:
    r = _herdr("pane", "split", "--pane", target, "--direction", direction,
               "--ratio", str(ratio), "--cwd", cwd, "--env", "XCHECK_LANE=1", "--no-focus", ctx=ctx)
    try:
        pane = r["pane"]["pane_id"]
    except (KeyError, TypeError) as e:
        raise HerdrError("pane split returned no pane id") from e
    if not isinstance(pane, str) or not pane:
        raise HerdrError("pane split returned no pane id")
    return pane


def _create_tab(cwd: str, ctx: dict, *, label: str = "", workspace_id: str | None = None) -> str:
    args = ["tab", "create"]
    if workspace_id:
        args.extend(["--workspace", workspace_id])
    args.extend(["--cwd", cwd])
    if label:
        args.extend(["--label", label])
    args.extend(["--env", "XCHECK_LANE=1", "--no-focus"])
    r = _herdr(*args, ctx=ctx)
    pane = None
    for container_key, field_key in (("root_pane", "pane_id"), ("pane", "pane_id"), ("tab", "root_pane_id")):
        container = r.get(container_key)
        if isinstance(container, dict) and isinstance(container.get(field_key), str) and container[field_key]:
            pane = container[field_key]
            break
    if pane is None and isinstance(r.get("pane_id"), str) and r["pane_id"]:
        pane = r["pane_id"]
    if not pane:
        raise HerdrError("tab create returned no pane id")
    return pane


def close_unlaunched_orphan(pane: str, lane_dir: Path, ctx: dict) -> bool:
    """Close a pane ONLY when provably unlaunched (unlocked, no launched.json, no exit.json)."""
    if not pane or not isinstance(ctx, dict) or not ctx.get("socket") or not ctx.get("session"):
        return False
    if (lane_dir / "launched.json").exists() or (lane_dir / "exit.json").exists():
        return False
    try:
        lock = hold_life(lane_dir / "alive", wait=False)
    except (BlockingIOError, OSError):
        return False
    try:
        if (lane_dir / "launched.json").exists() or (lane_dir / "exit.json").exists():
            return False
        try:
            _herdr("pane", "close", pane, ctx=ctx)
        except HerdrError:
            return False
        return True
    finally:
        lock.close()


def shell_command(argv: list[str]) -> str:
    return " ".join(shlex.quote(a) for a in argv)


def clean_shell_command(argv: list[str], *, env: dict[str, str] | None = None, lane=None) -> str:
    """Wrap `argv` in `/usr/bin/env -i` with a strict non-secret allowlist.

    Never embeds API key values on the command line or Herdr socket RPC payload.
    For explicit env-keyed OpenCode provider lanes, forwards only the lane's own
    key names via POSIX `${VAR:+"VAR=$VAR"}` shell expansion inside the pane.
    """
    clean = environment.clean_runner_env(env)
    parts = ["/usr/bin/env", "-i"]
    for key in sorted(clean):
        parts.append(shlex.quote(f"{key}={clean[key]}"))
    for key in environment.lane_required_provider_keys(lane):
        if re.fullmatch(r"[A-Z][A-Z0-9_]*", key):
            parts.append(f'${{{key}:+"{key}=${key}"}}')
    parts.extend(shlex.quote(a) for a in argv)
    return " ".join(parts)


def write_lane_launcher(lane_dir: Path, argv: list[str], *,
                        env: dict[str, str] | None = None, lane=None) -> str:
    """Write a short 0700 POSIX launcher script inside `lane_dir` and return a compact `/bin/sh` command.

    Keeps the `herdr pane run` line well below macOS's 1024-byte canonical-mode PTY limit
    (`MAX_CANON`) even when `PATH` and allowlisted environment variables exceed 1 KB, while
    preserving secret-free `${VAR:+...}` expansion inside the pane shell and `exec` replacement.
    """
    lane_dir.mkdir(parents=True, exist_ok=True)
    script = lane_dir / "launch.sh"
    body = "#!/bin/sh\nexec " + clean_shell_command(argv, env=env, lane=lane) + "\n"
    atomic_write(script, body)
    os.chmod(script, 0o700)
    return f"/bin/sh {shlex.quote(str(script))}"
