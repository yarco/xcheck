"""Parsing, public projection and coverage for the xcheck debate exchange.

Each round's frozen ADJUDICATION.blind.md carries one fenced ``xcheck-debate``
JSON array; private rows carry the round's blind id in ``source``. Pure
functions over text: no file IO, no CLI.
"""

from __future__ import annotations

import json
import re

from . import validate

_ROUND_PREFIX = {1: "P", 2: "O", 3: "R"}
_PUBLIC_FIELDS = ("id", "targets", "claim", "evidence")
_ID_RE = re.compile(r"[POR][1-9][0-9]*")
_BLIND_ID_RE = re.compile(r"(?<![a-z0-9])r-[0-9a-f]{8}(?![a-z0-9])", re.IGNORECASE)


def _no_duplicate_keys(pairs):
    row = {}
    for key, value in pairs:
        if key in row:
            raise ValueError(f"duplicate JSON key {key!r}")
        row[key] = value
    return row


def _valid_id(raw, where: str) -> str:
    if not isinstance(raw, str) or not _ID_RE.fullmatch(raw):
        raise ValueError(f"{where}: bad id {raw!r}; expected P, O or R plus a positive integer")
    return raw


def _check_targets(targets, where: str) -> list[str]:
    if not isinstance(targets, list) or not all(isinstance(t, str) and _ID_RE.fullmatch(t) for t in targets):
        raise ValueError(f"{where}: targets must be a list of valid argument ids")
    if len(set(targets)) != len(targets):
        raise ValueError(f"{where}: duplicate target ids {targets!r}")
    return list(targets)


def check_prose(value, name: str, where: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{where}: {name} must be a non-blank string")
    if hit := _BLIND_ID_RE.search(value):
        raise ValueError(f"{where}: leaked blind id {hit.group()!r} in {name}")
    if "MANIFEST_TAIL_TOKEN:" in value:
        raise ValueError(f"{where}: proof token in {name}")
    value.encode("utf-8")  # JSON permits escaped lone surrogates. Packets require UTF-8.
    return value


def _targets_ok(number: int, targets: list[str]) -> bool:
    if number == 1:
        return not targets
    if number == 2:
        return bool(targets) and all(t[0] == "P" for t in targets)
    return bool(targets) and any(t[0] == "O" for t in targets) and all(t[0] in "OP" for t in targets)


def parse_round(text: str, number: int, sources: dict[str, str], prior: list[dict]) -> list[dict]:
    """Validate one round's adjudication; return private rows with blind source -> lane.

    ``prior`` holds earlier rounds' returned rows and is the only legal target
    pool. An empty JSON array is allowed and returns ``[]`` (stop).
    """
    if not isinstance(text, str) or isinstance(number, bool) or not isinstance(number, int) \
            or number not in _ROUND_PREFIX:
        raise ValueError(f"need text str and round number 1, 2 or 3, got text={type(text).__name__}, number={number!r}")
    if not isinstance(sources, dict) or not all(
        isinstance(k, str) and k.strip() and isinstance(v, str) and v.strip() for k, v in sources.items()
    ):
        raise ValueError("sources must map non-blank blind ids to non-blank lane names")
    if not isinstance(prior, list):
        raise ValueError("prior must be a list of rows")
    prior_ids: set[str] = set()
    for row in prior:
        if not isinstance(row, dict) or not isinstance(row.get("id"), str):
            raise ValueError("prior rows must be dicts with a string id")
        prior_ids.add(row["id"])
    blocks = validate.fenced_blocks(text, ("xcheck-debate",), strict=True)
    if len(blocks) != 1:
        raise ValueError(f"expected exactly one xcheck-debate fence, found {len(blocks)}")
    try:
        data = json.loads(blocks[0], object_pairs_hook=_no_duplicate_keys)
    except (json.JSONDecodeError, RecursionError) as exc:
        raise ValueError(f"xcheck-debate fence holds invalid JSON: {exc}") from None
    if not isinstance(data, list):
        raise ValueError("xcheck-debate fence must hold a JSON array of rows")
    rows = public_rows(data, private=True)
    for index, (item, row) in enumerate(zip(data, rows, strict=True)):
        where = f"row {index}"
        row_id = row["id"]
        if not row_id.startswith(_ROUND_PREFIX[number]):
            raise ValueError(f"{where}: bad id {row_id!r} for round {number}")
        if row_id in prior_ids:
            raise ValueError(f"{where}: duplicate id {row_id!r}")
        targets = row["targets"]
        for target in targets:
            if target not in prior_ids:
                raise ValueError(f"{where}: stale target {target!r}; no admitted argument with that id")
        if not _targets_ok(number, targets):
            raise ValueError(
                f"{where}: targets {targets!r} break the round {number} rules "
                "(1: empty, 2: proposals only, 3: objections plus optional proposals)"
            )
        source = item["source"]
        if not isinstance(source, str) or source not in sources:
            raise ValueError(f"{where}: source must be a current-round blind id present in sources")
        row["source"] = sources[source]
    return rows


def public_rows(rows: list[dict], *, private: bool = True) -> list[dict]:
    """Validate the exact input fields and project arguments without attribution."""
    if not isinstance(rows, list):
        raise ValueError("rows must be a list")
    expected = set(_PUBLIC_FIELDS)
    if private:
        expected.add("source")
    out = []
    seen = set()
    for index, row in enumerate(rows):
        where = f"row {index}"
        if not isinstance(row, dict):
            raise ValueError(f"{where}: each row must be a JSON object")
        if row.keys() != expected:
            raise ValueError(f"{where}: missing {sorted(expected - row.keys())}, unknown {sorted(row.keys() - expected)}")
        row_id = _valid_id(row["id"], where)
        if row_id in seen:
            raise ValueError(f"{where}: duplicate id {row_id!r}")
        seen.add(row_id)
        out.append({"id": row_id, "targets": _check_targets(row["targets"], where),
                    "claim": check_prose(row["claim"], "claim", where),
                    "evidence": check_prose(row["evidence"], "evidence", where)})
    return out


def coverage(rows: list[dict]) -> dict:
    """Structural coverage of accumulated private rows.

    ``complete`` needs >= 2 distinct opening (proposal) lanes and a linked
    proposal -> objection -> reply chain spanning >= 2 lanes within the chain.
    ``unanswered`` lists objection ids no reply targets.
    """
    if not isinstance(rows, list):
        raise ValueError("rows must be a list")
    by_id: dict[str, dict] = {}
    for index, row in enumerate(rows):
        if not isinstance(row, dict) or not isinstance(row.get("id"), str) \
                or "source" not in row or not isinstance(row.get("targets"), list):
            raise ValueError(f"row {index}: coverage rows need a string id, a source lane and a targets list")
        by_id[row["id"]] = row
    proposals = {i: r for i, r in by_id.items() if i.startswith("P") and _ID_RE.fullmatch(i)}
    objections = {i: r for i, r in by_id.items() if i.startswith("O") and _ID_RE.fullmatch(i)}
    replies = [r for i, r in by_id.items() if i.startswith("R") and _ID_RE.fullmatch(i)]
    answered = {t for r in replies for t in r["targets"] if isinstance(t, str)}
    unanswered = sorted((o for o in objections if o not in answered), key=lambda i: (len(i), i))
    opening = {r["source"] for r in proposals.values()}
    linked = any(
        len({proposals[p]["source"], objections[o]["source"], r["source"]}) >= 2
        for r in replies
        for o in r["targets"]
        if isinstance(o, str) and o in objections
        for p in objections[o]["targets"]
        if isinstance(p, str) and p in proposals
    )
    return {"complete": len(opening) >= 2 and linked, "unanswered": unanswered}
