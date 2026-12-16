"""Attended debate: only the host's frozen arguments cross the round boundary."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from . import debate_claims as claims
from . import debate_packet as packet
from . import blind, files


def _settled(base: Path) -> tuple[str, dict[str, str], str]:
    """Only inspect attribution once a settled round has a recorded reveal."""
    if not (base / ".done").is_file() or not (base / "reveal.json").is_file():
        raise ValueError(f"{base}: wait for settlement and reveal with an adjudication first")
    run = files.Run.load(base)
    if not run.blind:
        raise ValueError(f"{base}: debate needs a blind run")
    reveal = json.loads((base / "reveal.json").read_text(encoding="utf-8"))
    manifest = json.loads((base / "blind/MANIFEST.json").read_text(encoding="utf-8"))
    if reveal["xcheck_id"] != manifest["xcheck_id"]:
        raise ValueError(f"{base}: reveal does not match blind manifest")
    adj = base / "ADJUDICATION.blind.md"
    meta = reveal.get("adjudication")
    if not meta or adj.is_symlink() or meta["path"] != str(adj):
        raise ValueError(f"{base}: expected reveal bound to {adj.name}")
    raw = adj.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    if digest != meta["sha256"]:
        raise ValueError(f"{base}: adjudication changed after reveal")
    key = blind.load_key(base)
    if not key or key["xcheck_id"] != reveal["xcheck_id"]:
        raise ValueError(f"{base}: missing or mismatched reviewer key")
    reviews = {r["blind_id"]: r["status"] for r in manifest["reviews"]}
    sources = {}
    if [r["blind_id"] for r in reveal["mapping"]] != list(reviews):
        raise ValueError(f"{base}: unexpected reveal mapping")
    for entry in reveal["mapping"]:
        name, bid = entry["lane"], entry["blind_id"]
        if name not in run.lanes or key["lanes"][name]["blind_id"] != bid:
            raise ValueError(f"{base}: inconsistent reviewer mapping")
        record = json.loads((run.lane_dir(name) / "exit.json").read_text(encoding="utf-8"))
        if record["status"] != entry["status"]:
            raise ValueError(f"{base}: reveal disagrees with terminal lane status")
        if record["status"] == reviews[bid] == "done":
            sources[bid] = name
    return raw.decode("utf-8"), sources, digest


def _history(bases: list[Path], *, advance: bool) -> tuple[list[dict], list[str]]:
    if not 1 <= len(bases) + int(advance) <= 3:
        raise ValueError("a debate has one to three rounds")
    rows, parents = [], []
    for number, path in enumerate(bases, 1):
        base = path.resolve()
        if not base.is_relative_to(files.ROOT.resolve()):
            raise ValueError(f"debate history must be under {files.ROOT}")
        try:
            text, sources, digest = _settled(base)
            packet.check_history(base / ".packet", parents, claims.public_rows(rows))
            current = claims.parse_round(text, number, sources, rows)
        except (KeyError, TypeError, AttributeError, IndexError, OSError) as e:
            raise ValueError(f"{base}: invalid debate record ({e})") from None
        if advance or number < len(bases):
            consensus = base / "CONSENSUS.md"
            if not consensus.is_file() or not consensus.read_text(encoding="utf-8").strip():
                raise ValueError(f"{base}: write CONSENSUS.md before continuing")
            if number == 1 and len({r["source"] for r in current}) < 2:
                raise ValueError("stop: need proposals from two distinct reviewers")
            if number == 2 and not current:
                raise ValueError("stop: no open objections")
        rows.extend(current)
        parents.append(digest)
    return rows, parents


def prepare(template: Path, base: Path, after: list[Path]) -> None:
    rows, parents = _history(after, advance=True)
    packet.prepare(template, base, parents, claims.public_rows(rows))


def report(bases: list[Path]) -> dict:
    rows, _ = _history(bases, advance=False)
    return {"rounds": len(bases), **claims.coverage(rows), "arguments": rows}
