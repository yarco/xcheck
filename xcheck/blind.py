"""Two-phase double-blind result delivery: CSPRNG blind IDs, atomic bundle, read-only reveal.

Cooperative anti-spoilage for single-operator hosts: xcheck (never peers) assigns
per-run CSPRNG blind IDs at launch, stores the mapping only in BASE/.blind-key.json
(0600, outside run.json), atomically materializes BASE/blind/ once all lanes settle
with uniform file mtimes and pure contract notes, keeps non-answering operational
failures named immediately, and reveals attribution read-only via `status --reveal`.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shutil
import tempfile
import time
from pathlib import Path

from . import freeroster, validate
from .files import Run, now
from .types import Lane

KEY_FILE = ".blind-key.json"
BLIND_DIR = "blind"
REVEAL_FILE = "reveal.json"
ANSWER_STATUSES = frozenset({"done", "invalid"})
MAX_ADJUDICATION_BYTES = 10 * 1024 * 1024

_FAMILY_PREFIXES = (
    ("claude", re.compile(r"^claude(?:[-._\d]|$)")),
    ("gpt", re.compile(r"^(?:gpt|o[134])(?:[-._\d]|$)")),
    ("gemini", re.compile(r"^gemini(?:[-._\d]|$)")),
    ("grok", re.compile(r"^grok(?:[-._\d]|$)")),
    ("swe", re.compile(r"^swe(?:[-._\d]|$)")),
    ("mistral", re.compile(r"^(?:mistral|devstral|codestral|magistral)(?:[-._\d]|$)")),
    ("glm", re.compile(r"^(?:zai-)?glm(?:[-._\d]|$)")),
    ("nemotron", re.compile(r"^nemotron(?:[-._\d]|$)")),
    ("qwen", re.compile(r"^qwen(?:[-._\d]|$)")),
    ("deepseek", re.compile(r"^deepseek(?:[-._\d]|$)")),
    ("llama", re.compile(r"^llama(?:[-._\d]|$)")),
    ("kimi", re.compile(r"^kimi(?:[-._\d]|$)")),
    ("minimax", re.compile(r"^minimax(?:[-._\d]|$)")),
)


def is_answering_status(status: str | None) -> bool:
    """Statuses that represent a completed/contract-graded peer answer."""
    return status in ANSWER_STATUSES


def is_blind_answer(record: dict) -> bool:
    """Single shared predicate deciding whether a settled lane enters BASE/blind/."""
    return is_answering_status(record.get("status")) and int(record.get("result_bytes") or 0) > 0


def model_family(lane: Lane) -> str:
    """Model lineage key used for same-family correlation across harnesses."""
    if lane.kind == "viktor":
        return f"viktor-{lane.model}"
    base = freeroster.family(lane)
    for canonical, pattern in _FAMILY_PREFIXES:
        if pattern.match(base):
            return canonical
    return base


def key_path(base: Path) -> Path:
    return base / KEY_FILE


def reveal_path(base: Path) -> Path:
    return base / REVEAL_FILE


def blind_dir(base: Path) -> Path:
    return base / BLIND_DIR


def is_revealed(base: Path) -> bool:
    return reveal_path(base).is_file()


def is_active(run: Run) -> bool:
    """True while this run must render blinded projections (before reveal)."""
    return bool(getattr(run, "blind", False)) and not is_revealed(run.base)


def create_key(base: Path, lanes: dict[str, Lane]) -> dict:
    """Create BASE/.blind-key.json once at launch with CSPRNG blind IDs and shuffled order."""
    xcheck_id = secrets.token_hex(6)
    used: set[str] = set()
    entries: dict[str, dict[str, str]] = {}
    for name, lane in lanes.items():
        while True:
            bid = f"r-{secrets.token_hex(4)}"
            if bid not in used:
                used.add(bid)
                break
        entries[name] = {"blind_id": bid, "family": model_family(lane)}
    order = [entry["blind_id"] for entry in entries.values()]
    secrets.SystemRandom().shuffle(order)
    payload = {"version": 1, "xcheck_id": xcheck_id, "lanes": entries, "order": order}
    path = key_path(base)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(payload, indent=2) + "\n")
    except BaseException:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return payload


def load_key(base: Path) -> dict | None:
    try:
        data = json.loads(key_path(base).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("lanes"), dict):
        return None
    return data


def lane_order_seed(base: Path, lane_name: str) -> str | None:
    """Deterministic per-run, per-lane seed for evidence permutation in blind runs."""
    key = load_key(base)
    if key is None:
        return None
    xcheck_id = key.get("xcheck_id")
    if not isinstance(xcheck_id, str) or not xcheck_id:
        return None
    return hashlib.sha256(f"{xcheck_id}\0{lane_name}".encode("utf-8")).hexdigest()


_SEVERITY_RANK = {
    "critical": 5,
    "high": 4,
    "medium": 3,
    "low": 2,
    "info": 1,
    "unknown": 0,
}


def _finding_signature(finding: dict) -> str:
    loc = re.sub(r"\s+", " ", (finding.get("location") or "").strip().lower())
    claim_tokens = re.findall(r"[a-z0-9_]+", (finding.get("claim") or "").lower())
    norm_claim = " ".join(claim_tokens)
    return f"{loc}||{norm_claim}" if loc else norm_claim


def summarize_findings(entries: list[tuple[str, str, str]]) -> dict | None:
    """Aggregate structured findings across reviewers, preserving singletons and measuring diversity.

    `entries` is a sequence of `(reviewer_label, family_label, answer_text)`.
    Same-family reviewers count as one independent signal. Singletons (reported
    by exactly one independent family) are explicitly preserved alongside
    corroborated findings (`>= 2` independent families), and pairwise Jaccard
    similarity is computed across all finding-emitting families.
    Returns `None` when no structured findings blocks are present.
    """
    agg: dict[str, dict] = {}
    family_sets: dict[str, set[str]] = {}
    for reviewer_label, family_label, text in entries:
        extracted = validate.extract_findings(text)
        if not extracted:
            continue
        fam_keys = family_sets.setdefault(family_label, set())
        for item in extracted:
            sig = _finding_signature(item)
            if not sig:
                continue
            fam_keys.add(sig)
            bucket = agg.get(sig)
            if bucket is None:
                bucket = {
                    "signature": sig,
                    "severity": item["severity"],
                    "location": item["location"],
                    "claim": item["claim"],
                    "evidence": item["evidence"],
                    "ids": [item["id"]] if item["id"] else [],
                    "reviewers": [reviewer_label],
                    "families": [family_label],
                }
                agg[sig] = bucket
            else:
                if _SEVERITY_RANK.get(item["severity"], 0) > _SEVERITY_RANK.get(bucket["severity"], 0):
                    bucket["severity"] = item["severity"]
                if not bucket["location"] and item["location"]:
                    bucket["location"] = item["location"]
                if not bucket["evidence"] and item["evidence"]:
                    bucket["evidence"] = item["evidence"]
                if item["id"] and item["id"] not in bucket["ids"]:
                    bucket["ids"].append(item["id"])
                if reviewer_label not in bucket["reviewers"]:
                    bucket["reviewers"].append(reviewer_label)
                if family_label not in bucket["families"]:
                    bucket["families"].append(family_label)
    if not agg:
        return None

    corroborated: list[dict] = []
    singletons: list[dict] = []
    for sig, bucket in agg.items():
        record = {
            "severity": bucket["severity"],
            "location": bucket["location"],
            "claim": bucket["claim"],
            "evidence": bucket["evidence"],
            "ids": bucket["ids"],
            "reviewers": bucket["reviewers"],
            "families": bucket["families"],
            "independent_families": len(bucket["families"]),
        }
        if record["independent_families"] >= 2:
            corroborated.append((sig, record))
        else:
            singletons.append((sig, record))

    corroborated.sort(key=lambda pair: (
        -_SEVERITY_RANK.get(pair[1]["severity"], 0),
        -pair[1]["independent_families"],
        pair[0],
    ))
    singletons.sort(key=lambda pair: (
        -_SEVERITY_RANK.get(pair[1]["severity"], 0),
        pair[0],
    ))

    active_families = sorted(fam for fam, keys in family_sets.items() if keys)
    pairwise_jaccard: list[dict] = []
    for i, fa in enumerate(active_families):
        sa = family_sets[fa]
        for fb in active_families[i + 1:]:
            sb = family_sets[fb]
            shared = len(sa & sb)
            union = len(sa | sb)
            pairwise_jaccard.append({
                "pair": [fa, fb],
                "jaccard": round(shared / union, 4) if union else 0.0,
                "shared": shared,
                "union": union,
            })
    mean_jaccard = (
        round(sum(p["jaccard"] for p in pairwise_jaccard) / len(pairwise_jaccard), 4)
        if pairwise_jaccard else None
    )
    return {
        "total_unique_findings": len(corroborated) + len(singletons),
        "corroborated_count": len(corroborated),
        "singleton_count": len(singletons),
        "corroborated": [r for _, r in corroborated],
        "singletons": [r for _, r in singletons],
        "pairwise_jaccard": pairwise_jaccard,
        "mean_jaccard": mean_jaccard,
    }


def _opaque_family_labels(ordered: list[tuple[str, str, str, dict]], groups: dict[str, str]) -> dict[str, str]:
    """Map each blind id to an opaque family token (`g-*` if shared, `u-*` if unique)."""
    out: dict[str, str] = {}
    unique_idx = 0
    for _, bid, _family, _record in ordered:
        if bid in groups:
            out[bid] = groups[bid]
        else:
            unique_idx += 1
            out[bid] = f"u-{unique_idx}"
    return out


def _render_findings_md(summary: dict) -> list[str]:
    lines = [
        "",
        "## Structured findings (singleton-preserving)",
        "",
        f"- unique findings: {summary['total_unique_findings']} "
        f"({summary['corroborated_count']} corroborated across >=2 families; "
        f"{summary['singleton_count']} singleton(s) preserved for adjudication)",
    ]
    if summary.get("mean_jaccard") is not None:
        lines.append(f"- family diversity: mean pairwise Jaccard {summary['mean_jaccard']:.4f}")
    if summary.get("corroborated"):
        lines.append("")
        lines.append("### Corroborated")
        for f in summary["corroborated"]:
            loc = f" (`{f['location']}`)" if f["location"] else ""
            lines.append(
                f"- [{f['severity']}] {f['claim']}{loc} — {', '.join(f['reviewers'])} "
                f"({f['independent_families']} families)"
            )
    if summary.get("singletons"):
        lines.append("")
        lines.append("### Singletons (preserved)")
        for f in summary["singletons"]:
            loc = f" (`{f['location']}`)" if f["location"] else ""
            lines.append(f"- [{f['severity']}] {f['claim']}{loc} — {', '.join(f['reviewers'])}")
    return lines


def _policy_counts(record: dict) -> tuple[bool, bool]:
    """Return (has_policy_violation, has_mcp_policy_warning) for one exit record."""
    violation = False
    warning = False
    for diag in record.get("diagnostics") or ():
        if isinstance(diag, dict) and diag.get("kind") == "mcp_policy":
            if diag.get("outcome") == "succeeded":
                violation = True
            else:
                warning = True
    return violation, warning


def _contract_summary(text: str, contract: validate.Contract) -> tuple[str, str]:
    """Pure contract status and note derived solely from validate.check (zero harness notes)."""
    status, problems = validate.check(text, contract)
    return status, "; ".join(problems) or validate.COMPLETE


def _exit_record(run: Run, name: str) -> dict | None:
    try:
        return json.loads((run.lane_dir(name) / "exit.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _all_settled(run: Run) -> bool:
    return all((run.lane_dir(name) / "exit.json").exists() for name in run.lanes)


def _ordered_answered(run: Run, key: dict) -> tuple[list[tuple[str, str, str, dict]], int, int]:
    """Return (ordered_entries, policy_violations, policy_warnings) for all answered lanes.

    Each entry is (lane_name, blind_id, family, exit_record), ordered by the
    persisted launch-time shuffle in key["order"].
    """
    lane_map = key["lanes"]
    by_bid: dict[str, tuple[str, str, dict]] = {}
    violations = 0
    warnings = 0
    for name in run.lanes:
        record = _exit_record(run, name)
        if record is None or not is_blind_answer(record):
            continue
        meta = lane_map.get(name)
        if not isinstance(meta, dict) or not meta.get("blind_id"):
            raise RuntimeError(f"blind key missing entry for lane {name}")
        bid = meta["blind_id"]
        by_bid[bid] = (name, meta.get("family") or model_family(run.lane(name)), record)
        has_v, has_w = _policy_counts(record)
        if has_v:
            violations += 1
        if has_w:
            warnings += 1
    order = list(key.get("order") or ())
    ordered: list[tuple[str, str, str, dict]] = []
    seen: set[str] = set()
    for bid in order:
        if bid in by_bid:
            name, family, record = by_bid[bid]
            ordered.append((name, bid, family, record))
            seen.add(bid)
    for bid in sorted(by_bid):
        if bid not in seen:
            name, family, record = by_bid[bid]
            ordered.append((name, bid, family, record))
    return ordered, violations, warnings


def _assign_groups(ordered: list[tuple[str, str, str, dict]]) -> dict[str, str]:
    """Assign opaque correlation group tags (g-1, g-2, ...) only for shared families."""
    counts: dict[str, int] = {}
    for _, _, family, _ in ordered:
        counts[family] = counts.get(family, 0) + 1
    labels: dict[str, str] = {}
    result: dict[str, str] = {}
    for _, bid, family, _ in ordered:
        if counts[family] >= 2:
            if family not in labels:
                labels[family] = f"g-{len(labels) + 1}"
            result[bid] = labels[family]
    return result


def _render_manifest_md(manifest: dict) -> str:
    has_groups = any("group" in row for row in manifest["reviews"])
    lines = [
        f"# xcheck blind reviews — {manifest['xcheck_id']}",
        "",
        f"- answered: {manifest['answered_count']} of {manifest['total_lanes']} lanes"
        + (f" ({manifest['no_answer_count']} without an answer)" if manifest["no_answer_count"] else ""),
    ]
    if manifest.get("policy_violation_count"):
        lines.append(
            f"- warning: {manifest['policy_violation_count']} answering lane(s) recorded a policy violation; details on reveal"
        )
    if manifest.get("policy_warning_count"):
        lines.append(
            f"- note: {manifest['policy_warning_count']} answering lane(s) recorded an MCP policy warning; details on reveal"
        )
    if has_groups:
        lines.append("- same-family correlation: reviews sharing a `group` come from the same model family (count as one signal)")
    lines.append("")
    if has_groups:
        lines += ["| blind id | group | status | file | note |", "|---|---|---|---|---|"]
        for row in manifest["reviews"]:
            note = row["contract_note"].replace("|", "\\|").replace("\n", " ")
            lines.append(
                f"| {row['blind_id']} | {row.get('group', '-')} | {row['status']} | {row['file']} | {note} |"
            )
    else:
        lines += ["| blind id | status | file | note |", "|---|---|---|---|"]
        for row in manifest["reviews"]:
            note = row["contract_note"].replace("|", "\\|").replace("\n", " ")
            lines.append(f"| {row['blind_id']} | {row['status']} | {row['file']} | {note} |")
    if manifest.get("findings"):
        lines.extend(_render_findings_md(manifest["findings"]))
    return "\n".join(lines) + "\n"


def materialize(run: Run, *, settled_ts: float | None = None) -> dict:
    """Atomically materialize BASE/blind/ once all lanes have settled.

    Must be called only by the supervisor holding supervisor.alive after every
    lane has an exit.json (never on partial/interrupted runs).
    """
    key = load_key(run.base)
    if key is None:
        raise RuntimeError(f"missing {KEY_FILE} in {run.base}")
    ordered, violations, warnings = _ordered_answered(run, key)
    total = len(run.lanes)
    if not ordered:
        return {
            "xcheck_id": key["xcheck_id"],
            "dir": None,
            "total_lanes": total,
            "answered_count": 0,
            "no_answer_count": total,
            "auto_revealed": True,
            "policy_violation_count": 0,
            "policy_warning_count": 0,
            "reviews": [],
        }
    groups = _assign_groups(ordered)
    opaque_fams = _opaque_family_labels(ordered, groups)
    ts = float(time.time() if settled_ts is None else settled_ts)
    stage = Path(tempfile.mkdtemp(prefix=".blind-stage-", dir=run.base))
    try:
        reviews: list[dict] = []
        created_files: list[Path] = []
        finding_entries: list[tuple[str, str, str]] = []
        for name, bid, _family, _record in ordered:
            src = run.result_path(name, draft=False)
            if not src.is_file():
                raise RuntimeError(f"missing settled answer file for blind projection: {src.name}")
            raw = src.read_bytes()
            text = raw.decode("utf-8", errors="replace")
            finding_entries.append((bid, opaque_fams[bid], text))
            status, note = _contract_summary(text, run.contract)
            fname = f"{bid}.md"
            dst = stage / fname
            dst.write_bytes(raw)
            created_files.append(dst)
            entry = {
                "blind_id": bid,
                "file": fname,
                "status": status,
                "contract_note": note,
            }
            if bid in groups:
                entry["group"] = groups[bid]
            reviews.append(entry)
        manifest = {
            "xcheck_id": key["xcheck_id"],
            "total_lanes": total,
            "answered_count": len(reviews),
            "no_answer_count": total - len(reviews),
            "policy_violation_count": violations,
            "policy_warning_count": warnings,
            "reviews": reviews,
        }
        findings_summary = summarize_findings(finding_entries)
        if findings_summary is not None:
            manifest["findings"] = findings_summary
        manifest_json = stage / "MANIFEST.json"
        manifest_md = stage / "MANIFEST.md"
        manifest_json.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        manifest_md.write_text(_render_manifest_md(manifest), encoding="utf-8")
        created_files.extend([manifest_json, manifest_md])
        # Stamp every file in the blind bundle with one uniform mtime so
        # filesystem timestamps cannot leak lane completion order.
        for path in created_files:
            os.utime(path, (ts, ts))
        dest = blind_dir(run.base)
        backup = None
        if dest.exists():
            backup = run.base / f".blind-old-{os.getpid()}-{secrets.token_hex(4)}"
            os.replace(dest, backup)
        try:
            os.replace(stage, dest)
        except BaseException:
            if backup is not None and backup.exists() and not dest.exists():
                os.replace(backup, dest)
            raise
        if backup is not None:
            shutil.rmtree(backup, ignore_errors=True)
    except BaseException:
        shutil.rmtree(stage, ignore_errors=True)
        raise
    return {**manifest, "dir": BLIND_DIR}


def _read_only_manifest(run: Run) -> dict | None:
    """Read BASE/blind/MANIFEST.json or derive the same blind view read-only."""
    path = blind_dir(run.base) / "MANIFEST.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("reviews"), list):
            return {**data, "dir": BLIND_DIR}
    except (OSError, ValueError):
        pass
    key = load_key(run.base)
    if key is None:
        return None
    ordered, violations, warnings = _ordered_answered(run, key)
    total = len(run.lanes)
    if not ordered:
        return {
            "xcheck_id": key["xcheck_id"],
            "dir": None,
            "total_lanes": total,
            "answered_count": 0,
            "no_answer_count": total,
            "auto_revealed": True,
            "policy_violation_count": 0,
            "policy_warning_count": 0,
            "reviews": [],
        }
    groups = _assign_groups(ordered)
    opaque_fams = _opaque_family_labels(ordered, groups)
    reviews = []
    finding_entries: list[tuple[str, str, str]] = []
    for name, bid, _family, _record in ordered:
        src = run.result_path(name, draft=False)
        text = src.read_text(encoding="utf-8", errors="replace") if src.is_file() else ""
        finding_entries.append((bid, opaque_fams[bid], text))
        status, note = _contract_summary(text, run.contract)
        entry = {"blind_id": bid, "file": f"{bid}.md", "status": status, "contract_note": note}
        if bid in groups:
            entry["group"] = groups[bid]
        reviews.append(entry)
    out = {
        "xcheck_id": key["xcheck_id"],
        "dir": BLIND_DIR if blind_dir(run.base).is_dir() else None,
        "total_lanes": total,
        "answered_count": len(reviews),
        "no_answer_count": total - len(reviews),
        "policy_violation_count": violations,
        "policy_warning_count": warnings,
        "reviews": reviews,
    }
    findings_summary = summarize_findings(finding_entries)
    if findings_summary is not None:
        out["findings"] = findings_summary
    return out


def _blind_lane_rows(run: Run, *, auto_revealed: bool) -> list[dict]:
    """Per-lane rows for blind STATUS: answering lanes are merged to 'answered';
    non-answering lanes remain named with full operational detail."""
    rows: list[dict] = []
    for name in run.lanes:
        record = _exit_record(run, name)
        if record is None:
            rows.append({"lane": name, "status": "running", "reason": "no exit.json yet"})
            continue
        status = record.get("status", "failed")
        if is_answering_status(status) and not auto_revealed:
            rows.append({"lane": name, "status": "answered"})
            continue
        row = {"lane": name, **record}
        if auto_revealed:
            account = (run.accounts or {}).get(name)
            if account:
                row["account"] = account["name"]
        draft = run.result_path(name, draft=True)
        if draft.is_file():
            row["draft"] = str(draft.relative_to(run.base))
        rows.append(row)
    return rows


def build_status_artifacts(run: Run, *, settled: bool, manifest: dict | None = None) -> tuple[dict, str]:
    """Build (STATUS.json payload, STATUS.md text) for an unrevealed blind run."""
    key = load_key(run.base)
    xcheck_id = (manifest or {}).get("xcheck_id") or (key or {}).get("xcheck_id") or "blind"
    if settled and manifest is None:
        manifest = _read_only_manifest(run)
    auto_revealed = bool(settled and manifest is not None and manifest.get("answered_count", 0) == 0)
    rows = _blind_lane_rows(run, auto_revealed=auto_revealed)
    payload: dict = {
        "base": str(run.base),
        "mode": run.mode,
        "orch": run.orch,
        "started": run.started,
        "contract": vars(run.contract),
        "lanes": rows,
    }
    if settled and manifest is not None:
        # Store manifest with BASE-relative blind paths for STATUS.json consumers.
        status_reviews = [
            {**r, "file": f"{BLIND_DIR}/{r['file']}" if not r["file"].startswith(f"{BLIND_DIR}/") else r["file"]}
            for r in manifest.get("reviews", [])
        ]
        payload["blind"] = {**manifest, "reviews": status_reviews}
    else:
        payload["blind"] = {"xcheck_id": xcheck_id, "dir": None, "pending": True}
    text = _render_blind_status_md(run, rows, settled=settled, manifest=payload["blind"], auto_revealed=auto_revealed)
    return payload, text


def _render_blind_status_md(run: Run, rows: list[dict], *, settled: bool, manifest: dict, auto_revealed: bool) -> str:
    xcheck_id = manifest.get("xcheck_id", "blind")
    if auto_revealed:
        lines = [
            f"# xcheck status — {run.base}",
            "",
            f"- mode `{run.mode}` · orchestrator `{run.orch}` · started {run.started} · blind `{xcheck_id}` (auto-revealed: 0 answering lanes)",
            "",
            "| lane | status | seconds | note |",
            "|---|---|---|---|",
        ]
        for r in rows:
            note = (r.get("reason") or "").replace("|", "\\|").replace("\n", " ")
            if r.get("draft"):
                note = f"{note}; draft: {r['draft']}" if note else f"draft: {r['draft']}"
            lane = f"{r['lane']} ({r['account']})" if r.get("account") else r["lane"]
            lines.append(f"| {lane} | {r['status']} | {r.get('seconds', '')} | {note} |")
        return "\n".join(lines) + "\n"

    lines = [
        f"# xcheck status — {run.base}",
        "",
        f"- mode `{run.mode}` · orchestrator `{run.orch}` · started {run.started} · blind `{xcheck_id}`",
    ]
    if settled:
        if manifest.get("policy_violation_count"):
            lines.append(
                f"- warning: {manifest['policy_violation_count']} answering lane(s) recorded a policy violation; details on reveal"
            )
        if manifest.get("policy_warning_count"):
            lines.append(
                f"- note: {manifest['policy_warning_count']} answering lane(s) recorded an MCP policy warning; details on reveal"
            )
        reviews = manifest.get("reviews") or []
        has_groups = any("group" in r for r in reviews)
        lines += ["", f"## Blind reviews (`{run.base / BLIND_DIR}/`)", ""]
        if has_groups:
            lines += ["| blind id | group | status | file | note |", "|---|---|---|---|---|"]
            for r in reviews:
                note = (r.get("contract_note") or "").replace("|", "\\|").replace("\n", " ")
                lines.append(
                    f"| {r['blind_id']} | {r.get('group', '-')} | {r['status']} | {r['file']} | {note} |"
                )
        else:
            lines += ["| blind id | status | file | note |", "|---|---|---|---|"]
            for r in reviews:
                note = (r.get("contract_note") or "").replace("|", "\\|").replace("\n", " ")
                lines.append(f"| {r['blind_id']} | {r['status']} | {r['file']} | {note} |")

    lines += ["", "## Lanes", "", "| lane | status | seconds | note |", "|---|---|---|---|"]
    for r in rows:
        if r["status"] == "answered":
            lines.append(f"| {r['lane']} | answered |  | blinded until reveal |")
            continue
        note = (r.get("reason") or "").replace("|", "\\|").replace("\n", " ")
        if r.get("draft"):
            note = f"{note}; draft: {r['draft']}" if note else f"draft: {r['draft']}"
        lines.append(f"| {r['lane']} | {r['status']} | {r.get('seconds', '')} | {note} |")

    if settled:
        lines += [
            "",
            f"Adjudicate blind from `{run.base / BLIND_DIR}/`, then reveal provenance and full diagnostics:",
            f"xcheck status --base {run.base} --reveal --adjudication {run.base / 'ADJUDICATION.blind.md'}",
        ]
    else:
        lines += [
            "",
            f"Blind reviews will be published to `{run.base / BLIND_DIR}/` once all lanes settle.",
        ]
    return "\n".join(lines) + "\n"


def render_status(run: Run) -> str:
    """Read-only blind status rendering for observers (`wait`, `status`, `_still_running`)."""
    settled = _all_settled(run)
    _, text = build_status_artifacts(run, settled=settled)
    return text


def _verify_adjudication(base: Path, path: Path, expected_ids: list[str], *,
                         debate_round: int = 0, eligible: set[str] | None = None) -> dict:
    resolved = path.resolve()
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"adjudication file must be an existing regular file: {path}")
    for forbidden in (base / ".packet", blind_dir(base)):
        if resolved.is_relative_to(forbidden.resolve()):
            raise ValueError(f"adjudication file must not live inside {forbidden}")
    size = resolved.stat().st_size
    if size <= 0:
        raise ValueError(f"adjudication file is empty: {path}")
    if size > MAX_ADJUDICATION_BYTES:
        raise ValueError(f"adjudication file exceeds {MAX_ADJUDICATION_BYTES} bytes: {path}")
    raw = resolved.read_bytes()
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError(f"adjudication file must be UTF-8 text: {path}") from None
    if not text.strip():
        raise ValueError(f"adjudication file is blank: {path}")
    missing = [bid for bid in expected_ids if bid not in text]
    if missing:
        raise ValueError(
            f"adjudication file {path} must record rulings for every blind id "
            f"(missing: {', '.join(missing)})"
        )
    if debate_round:
        from . import debate_claims, debate_packet
        prior = debate_packet.read_exchange(base / ".packet", debate_round)
        debate_claims.parse_round(text, debate_round, {bid: bid for bid in eligible}, prior)
    return {
        "path": str(resolved),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "bytes": len(raw),
        "blind_ids_covered": list(expected_ids),
    }


def _named_rows(run: Run) -> list[dict]:
    rows = []
    for name in run.lanes:
        record = _exit_record(run, name)
        if record is None:
            record = {"status": "running", "reason": "no exit.json yet"}
        account = (run.accounts or {}).get(name)
        row = {"lane": name, **({"account": account["name"]} if account else {}), **record}
        if run.blind:
            draft = run.result_path(name, draft=True)
            ans = run.result_path(name, draft=False)
            if is_blind_answer(record) and ans.is_file():
                row["answer_path"] = str(ans.relative_to(run.base))
            elif draft.is_file():
                row["draft_path"] = str(draft.relative_to(run.base))
        rows.append(row)
    return rows


def reveal(run: Run, adjudication: Path | None = None, *, as_json: bool = False) -> str:
    """Read-only reveal of blind lane attribution, timings, and full diagnostics.

    Never overwrites supervisor-published STATUS.json or STATUS.md and never
    duplicates RESULT files. Records BASE/reveal.json once via O_CREAT|O_EXCL.
    """
    if not run.blind:
        rows = _named_rows(run)
        if as_json:
            return json.dumps(
                {"base": str(run.base), "blind": False, "mode": run.mode, "orch": run.orch,
                 "started": run.started, "lanes": rows},
                indent=2,
            )
        from . import run as run_mod
        return run_mod.render_named_status(run, rows)

    if not _all_settled(run):
        raise ValueError("cannot reveal while lanes are still pending; wait for settlement or cancel first")
    key = load_key(run.base)
    if key is None:
        raise ValueError(f"missing {KEY_FILE} in {run.base}")

    ordered, _, _ = _ordered_answered(run, key)
    expected_ids = [bid for _, bid, _, _ in ordered]
    rpath = reveal_path(run.base)
    existing = None
    if rpath.is_file():
        try:
            existing = json.loads(rpath.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            existing = None

    adj_meta = existing.get("adjudication") if isinstance(existing, dict) else None
    if existing is None:
        from . import debate_packet
        number = debate_packet.round_number(run.base / ".packet")
        if number and (adjudication is None or adjudication.resolve() != run.base / "ADJUDICATION.blind.md"):
            raise ValueError("debate reveal requires --adjudication BASE/ADJUDICATION.blind.md")
        if adjudication is not None:
            eligible = {bid for _, bid, _, record in ordered if record.get("status") == "done"}
            adj_meta = _verify_adjudication(run.base, adjudication, expected_ids,
                                            debate_round=number, eligible=eligible)

    mapping: list[dict] = []
    family_lanes: dict[str, list[str]] = {}
    named_finding_entries: list[tuple[str, str, str]] = []
    for name, bid, family, record in ordered:
        lane_obj = run.lane(name)
        account = (run.accounts or {}).get(name)
        ans = run.result_path(name, draft=False)
        if ans.is_file():
            named_finding_entries.append((name, family, ans.read_text(encoding="utf-8", errors="replace")))
        entry = {
            "blind_id": bid,
            "file": f"{BLIND_DIR}/{bid}.md",
            "answer_path": str(ans.relative_to(run.base)) if ans.is_file() else None,
            "lane": name,
            "kind": lane_obj.kind,
            "model": lane_obj.model,
            "effort": lane_obj.effort,
            "family": family,
            "account": account["name"] if account else None,
            "status": record.get("status", "failed"),
            "seconds": record.get("seconds"),
            "reason": record.get("reason", ""),
            "diagnostics": record.get("diagnostics", []),
        }
        mapping.append(entry)
        family_lanes.setdefault(family, []).append(name)

    correlation = {fam: members for fam, members in family_lanes.items() if len(members) >= 2}
    findings_summary = summarize_findings(named_finding_entries)
    drafts = {}
    for name in run.lanes:
        record = _exit_record(run, name) or {}
        if not is_blind_answer(record):
            draft = run.result_path(name, draft=True)
            if draft.is_file():
                drafts[name] = str(draft.relative_to(run.base))

    rows = _named_rows(run)
    record_payload = {
        "version": 1,
        "xcheck_id": key["xcheck_id"],
        "revealed_at": (existing or {}).get("revealed_at") or now(),
        "adjudication": adj_meta,
        "mapping": mapping,
        "correlation_groups": correlation,
        "drafts": drafts,
    }
    if findings_summary is not None:
        record_payload["findings"] = findings_summary
    if existing is None:
        try:
            fd = os.open(rpath, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    fh.write(json.dumps(record_payload, indent=2) + "\n")
            except BaseException:
                rpath.unlink(missing_ok=True)
                raise
        except FileExistsError:
            try:
                loaded = json.loads(rpath.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    record_payload["revealed_at"] = loaded.get("revealed_at", record_payload["revealed_at"])
                    record_payload["adjudication"] = loaded.get("adjudication")
            except (OSError, ValueError):
                pass

    full = {
        "base": str(run.base),
        "blind": True,
        "revealed": True,
        **record_payload,
        "mode": run.mode,
        "orch": run.orch,
        "started": run.started,
        "contract": vars(run.contract),
        "lanes": rows,
    }
    if as_json:
        return json.dumps(full, indent=2)

    lines = [
        f"# xcheck reveal — {run.base}",
        "",
        f"- blind `{record_payload['xcheck_id']}` · revealed {record_payload['revealed_at']}",
    ]
    adj = record_payload["adjudication"]
    if adj:
        lines.append(f"- adjudication: `{adj['path']}` (`sha256:{adj['sha256'][:12]}`)")
    else:
        lines.append("- adjudication: none supplied")
    if mapping:
        lines += [
            "",
            "## Attribution",
            "",
            "| blind id | lane | model | effort | family | status | seconds | answer |",
            "|---|---|---|---|---|---|---|---|",
        ]
        for m in mapping:
            lane_label = f"{m['lane']} ({m['account']})" if m.get("account") else m["lane"]
            lines.append(
                f"| {m['blind_id']} | {lane_label} | {m['model']} | {m['effort'] or '-'} "
                f"| {m['family']} | {m['status']} | {m['seconds'] if m['seconds'] is not None else ''} "
                f"| {m['answer_path'] or m['file']} |"
            )
    if correlation:
        lines += ["", "## Same-family correlation (treat as one signal)", ""]
        for fam, members in sorted(correlation.items()):
            lines.append(f"- `{fam}`: {', '.join(members)}")
    if findings_summary is not None:
        lines.extend(_render_findings_md(findings_summary))
    if drafts:
        lines += ["", "## Diagnostic drafts (non-final leads)", ""]
        for lane_name, rel in sorted(drafts.items()):
            lines.append(f"- `{lane_name}`: `{rel}`")
    lines += [
        "",
        "## Full status",
        "",
        "| lane | status | seconds | note |",
        "|---|---|---|---|",
    ]
    for r in rows:
        note = (r.get("reason") or "").replace("|", "\\|").replace("\n", " ")
        lane_label = f"{r['lane']} ({r['account']})" if r.get("account") else r["lane"]
        lines.append(f"| {lane_label} | {r['status']} | {r.get('seconds', '')} | {note} |")
    return "\n".join(lines) + "\n"
