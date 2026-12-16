"""Packet preflight and RESULT validation. Pure functions over text."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote

COMPLETE = "RESULT_COMPLETE"
INVALID = "RESULT_INVALID"

PACKET_FILES = frozenset({"PACKET.md", "PROMPT.md"})
PACKET_DIRS = frozenset({"evidence"})
# Pre-launch runtime file created by `run.detach()` before `run.start()` runs
# (and retained after a pre-launch refusal while BASE stays usable).
PRELAUNCH_RUNTIME_FILES = frozenset({"supervisor.log"})

_INLINE_CODE_RE = re.compile(r"(`+)(?!`)(.+?)(?<!`)\1(?!`)")
_REF_LINK_DEF_RE = re.compile(r"^[ ]{0,3}\[[^\]]+\]:[ \t]*(.+)$")
_MD_LINK_RE = re.compile(r"(?<![A-Za-z0-9_])!?\[[^\]\n]*\]\(((?:[^()\n]|\([^()\n]*\))+)\)")
_URL_RE = re.compile(r"\b(?:[A-Za-z][A-Za-z0-9+.-]*://|mailto:)[^\s<>()\[\]{}\"']+")
_PROSE_REF_RE = re.compile(
    r"(?<![A-Za-z0-9_./\\:@-])("
    r"\.\.?/[^\s`<>\"'()\[\]{}|]+"
    r"|evidence/[^\s`<>\"'()\[\]{}|]*"
    r"|[A-Za-z0-9_-]+/\.\./[^\s`<>\"'()\[\]{}|]+)"
)
_SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
_LINE_SUFFIX_RE = re.compile(r":L?\d+(?:[:-]L?\d+)*$")
_FILE_EXT_RE = re.compile(r"\.[A-Za-z][A-Za-z0-9_-]{0,9}$")
_CODE_EXPR_CHARS = frozenset("'\"|&;$=()")
_PLACEHOLDER_CHARS = frozenset("*?<>{}")


class PacketError(Exception):
    pass


@dataclass(frozen=True)
class Contract:
    require: str      # heading keyword the answer schema forces, e.g. VERDICT
    proof_target: str  # BASE-relative path
    token: str        # last non-empty line of the proof target


def _one(lines: list[str], pattern: str, what: str, where: str) -> re.Match:
    hits = [m for m in (re.match(pattern, line) for line in lines) if m]
    if len(hits) != 1:
        raise PacketError(f"{where} must contain exactly one {what} line (found {len(hits)})")
    return hits[0]


def _fmt_list(items: list[str], limit: int = 5) -> str:
    shown = ", ".join(items[:limit])
    return f"{shown} (+{len(items) - limit} more)" if len(items) > limit else shown


def _validate_proof_target(base: Path, target: str, packet: Path, prompt: Path, evidence: Path) -> Path:
    if target.endswith("/"):
        raise PacketError(f"proof target {target!r} must be a file path, not a directory")
    target_path = Path(target)
    if target_path.is_absolute():
        raise PacketError(f"proof target {target!r} must be BASE-relative")
    base_real = base.resolve()
    resolved = (base / target_path).resolve()
    if not resolved.is_relative_to(base_real):
        raise PacketError(f"proof target {target!r} must be an existing file inside BASE")
    if ".." in target_path.parts:
        raise PacketError(
            f"proof target {target!r} must not contain '..' segments; "
            "use a direct path inside BASE (PACKET.md, PROMPT.md or evidence/)"
        )
    evidence_real = evidence.resolve()
    if resolved == evidence_real:
        raise PacketError(f"proof target {target!r} must be an existing file inside BASE")
    in_packet = (
        resolved in {packet.resolve(), prompt.resolve()}
        or resolved.is_relative_to(evidence_real)
    )
    if not in_packet:
        raise PacketError(f"proof target {target!r} is not staged: use PACKET.md, PROMPT.md or evidence/")
    if not resolved.is_file():
        raise PacketError(f"proof target {target!r} must be an existing file inside BASE")
    return resolved


def strip_fenced_blocks(text: str) -> str:
    """Remove CommonMark fenced code blocks (``` or ~~~), including inside blockquotes."""
    out: list[str] = []
    fence_char = ""
    fence_len = 0
    fence_quote = 0
    for line in text.splitlines():
        stripped = line
        quote = 0
        while True:
            m = re.match(r"^[ ]{0,3}>[ ]?", stripped)
            if not m:
                break
            quote += 1
            stripped = stripped[m.end():]
        if fence_char:
            if fence_quote and quote < fence_quote:
                fence_char = ""
                fence_len = 0
                fence_quote = 0
            else:
                close = re.match(r"^[ ]{0,3}(`{3,}|~{3,})[ \t]*$", stripped)
                if close and close.group(1)[0] == fence_char and len(close.group(1)) >= fence_len:
                    fence_char = ""
                    fence_len = 0
                    fence_quote = 0
                continue
        open_m = re.match(r"^[ ]{0,3}(`{3,}|~{3,})(.*)$", stripped)
        if open_m:
            marker, info = open_m.group(1), open_m.group(2)
            # Backtick fence info strings cannot contain backticks (otherwise it is
            # an inline code span like ```foo``` on a single line).
            if marker[0] == "~" or "`" not in info:
                fence_char = marker[0]
                fence_len = len(marker)
                fence_quote = quote
                continue
        out.append(line)
    return "\n".join(out)


def _safe_exists(path: Path, *, is_dir: bool = False) -> bool:
    try:
        return path.is_dir() if is_dir else path.exists()
    except (OSError, ValueError):
        return False


def _extract_link_dest(raw: str) -> str:
    s = raw.strip()
    if not s:
        return ""
    if s.startswith("<"):
        end = s.find(">")
        return s[1:end].strip() if end > 0 else ""
    parts = s.split(None, 1)
    if len(parts) == 2:
        rest = parts[1].strip()
        if not (len(rest) >= 2 and (
            (rest[0] == '"' and rest[-1] == '"')
            or (rest[0] == "'" and rest[-1] == "'")
            or (rest[0] == "(" and rest[-1] == ")")
        )):
            return ""
    return parts[0]


def _is_placeholder(path: str) -> bool:
    if any(ch in _PLACEHOLDER_CHARS for ch in path):
        return True
    parts = [p for p in path.split("/") if p]
    return "..." in parts


def _exists_inside_base(base: Path, rel: str) -> bool:
    parts = Path(rel).parts
    if not parts or parts[0] == ".." or ".." in parts:
        return False
    return _safe_exists(base / rel)


def _clean_ref_token(token: str, base: Path) -> str | None:
    """Strip surrounding prose punctuation/emphasis; return None if it is a placeholder."""
    s = token.strip()
    while s:
        if s[-1] in ",;:!?":
            s = s[:-1]
            continue
        if s[-1] == "." and not s.endswith("..."):
            if s.endswith("/.") or not _exists_inside_base(base, s):
                s = s[:-1]
                continue
        if s.endswith("**") and not s.endswith("/**"):
            s = s[:-2]
            continue
        if s.endswith("__") and not s.endswith("/__"):
            s = s[:-2]
            continue
        if s[-1] in "*_":
            if len(s) >= 2 and s[-2] in "/\\":
                break
            if _exists_inside_base(base, s):
                break
            s = s[:-1]
            continue
        break
    if not s or _is_placeholder(s):
        return None
    return s


def _strip_locators(path: str, *, from_link: bool) -> list[str]:
    raw_variants = [path]
    no_frag = path.split("#", 1)[0]
    if no_frag and no_frag not in raw_variants:
        raw_variants.append(no_frag)
    no_line = _LINE_SUFFIX_RE.sub("", no_frag)
    if no_line and no_line not in raw_variants:
        raw_variants.append(no_line)
    if not from_link:
        return raw_variants
    out: list[str] = []
    for item in raw_variants:
        if item not in out:
            out.append(item)
        decoded = unquote(item)
        if decoded and decoded not in out:
            out.append(decoded)
    return out


def _normalize_snapshotted_parts(rel: str) -> tuple[tuple[str, ...] | None, bool]:
    """Normalize a BASE-relative path without leaving BASE or traversing non-staged dirs."""
    stack: list[str] = []
    used_parent = False
    for part in Path(rel).parts:
        if part in ("", "."):
            continue
        if part == "..":
            used_parent = True
            if not stack or stack[0] != "evidence":
                return None, True
            stack.pop()
        else:
            stack.append(part)
    return tuple(stack), used_parent


def _classify_packet_ref(base: Path, raw: str, *, from_link: bool) -> tuple[str | None, str | None]:
    """Return (None, None) when valid/ignored, or ('outside'|'missing', display_path)."""
    if from_link:
        s = raw.strip()
        if not s or s.startswith(("#", "//", "/")) or _SCHEME_RE.match(s):
            return None, None
        if _is_placeholder(s):
            return None, None
        head = s.split("#", 1)[0]
        if "/" not in head and not _FILE_EXT_RE.search(head):
            return None, None
        cleaned = s
    else:
        cleaned = _clean_ref_token(raw, base)
        if not cleaned:
            return None, None

    variants = _strip_locators(cleaned, from_link=from_link)
    saw_inside = False
    for candidate in variants:
        if not candidate or _is_placeholder(candidate):
            return None, None
        cand_parts = Path(candidate).parts
        if not cand_parts or cand_parts == ("..",):
            return None, None
        if Path(candidate).is_absolute():
            return None, None
        norm, used_parent = _normalize_snapshotted_parts(candidate)
        if norm is None:
            continue
        if not norm:
            if not used_parent or _safe_exists(base / candidate):
                return None, None
            saw_inside = True
            continue
        ends_slash = candidate.endswith("/")
        if norm in (("PACKET.md",), ("PROMPT.md",)):
            if not ends_slash and (not used_parent or _safe_exists(base / candidate)):
                return None, None
            if used_parent:
                saw_inside = True
            continue
        if norm[0] == "evidence":
            saw_inside = True
            target = base / candidate if used_parent else base.joinpath(*norm)
            if _safe_exists(target, is_dir=ends_slash):
                return None, None

    display = _LINE_SUFFIX_RE.sub("", cleaned.split("#", 1)[0]) or cleaned
    if saw_inside:
        return "missing", display
    return "outside", display


def _iter_packet_refs(base: Path, packet_text: str):
    """Yield (raw_ref, from_link) candidates from non-fenced PACKET.md content."""
    for line in strip_fenced_blocks(packet_text).splitlines():
        # Pass 1: inline code spans. Only inspect single-token path-shaped spans so
        # commands and code expressions like `go test ./...` or `import x from './a'`
        # never trigger false positives.
        def _take_code(match: re.Match) -> str:
            code = match.group(2).strip()
            if (code and not any(ch.isspace() for ch in code)
                    and not code.startswith("/") and not _SCHEME_RE.match(code)
                    and (code.startswith(("./", "../", "evidence/")) or "/../" in code)):
                if not any(ch in _CODE_EXPR_CHARS for ch in code) or _exists_inside_base(base, code):
                    code_refs.append((code, False))
            return " " * len(match.group(0))

        code_refs: list[tuple[str, bool]] = []
        rest = _INLINE_CODE_RE.sub(_take_code, line)
        yield from code_refs

        # Pass 2: reference-style link definitions (`[id]: path`).
        ref_def = _REF_LINK_DEF_RE.match(rest)
        if ref_def:
            dest = _extract_link_dest(ref_def.group(1))
            if dest:
                yield dest, True
                continue

        # Pass 3: inline Markdown links and images (`[label](dest)`).
        link_refs: list[tuple[str, bool]] = []

        def _take_link(match: re.Match) -> str:
            dest = _extract_link_dest(match.group(1))
            if not dest:
                return match.group(0)
            link_refs.append((dest, True))
            return " " * len(match.group(0))

        rest = _MD_LINK_RE.sub(_take_link, rest)
        yield from link_refs

        # Pass 4: plain-prose explicit relative paths (`./...`, `../...`, `evidence/...`).
        rest = _URL_RE.sub(lambda m: " " * len(m.group(0)), rest)
        for match in _PROSE_REF_RE.finditer(rest):
            yield match.group(1), False


def _check_packet_references(base: Path, packet_text: str) -> None:
    outside: list[str] = []
    missing: list[str] = []
    seen_outside: set[str] = set()
    seen_missing: set[str] = set()
    for raw, from_link in _iter_packet_refs(base, packet_text):
        kind, display = _classify_packet_ref(base, raw, from_link=from_link)
        if kind == "outside" and display and display not in seen_outside:
            seen_outside.add(display)
            outside.append(display)
        elif kind == "missing" and display and display not in seen_missing:
            seen_missing.add(display)
            missing.append(display)
    parts = []
    if outside:
        parts.append(
            "PACKET.md references paths outside the snapshotted packet "
            f"(only PACKET.md, PROMPT.md and evidence/ reach peers): {_fmt_list(outside)}; "
            "stage them under evidence/ and update PACKET.md"
        )
    if missing:
        parts.append(
            f"PACKET.md references missing staged paths under evidence/: {_fmt_list(missing)}; "
            "stage them under evidence/ or fix PACKET.md"
        )
    if parts:
        raise PacketError("; ".join(parts))


def preflight(base: Path, *, allow_runtime: bool = True) -> Contract:
    """Check the staged packet before any spend."""
    packet, prompt, evidence = base / "PACKET.md", base / "PROMPT.md", base / "evidence"
    for f in (packet, prompt):
        if f.is_symlink():
            raise PacketError(f"staged files must not be symlinks: {f.name}")
        if not f.is_file():
            raise PacketError(f"missing {f.name}")
    if evidence.is_symlink():
        raise PacketError("staged files must not be symlinks: evidence")
    if evidence.exists() and not evidence.is_dir():
        raise PacketError("evidence in BASE must be a directory")
    # Lanes get copies; a symlink would copy whatever it points at, outside BASE.
    links = [p.name for p in base.iterdir() if p.is_symlink()]
    if evidence.is_dir():
        links.extend(str(p.relative_to(base)) for p in evidence.rglob("*") if p.is_symlink())
    if links:
        links.sort()
        raise PacketError(f"staged files must not be symlinks: {', '.join(links[:5])}")
    try:
        packet_text = packet.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        raise PacketError("PACKET.md is not UTF-8 text") from None
    try:
        prompt_text = prompt.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        raise PacketError("PROMPT.md is not UTF-8 text") from None
    p_lines = packet_text.splitlines()
    target = _one(p_lines, r"^Proof target:\s*(\S+)\s*$", "'Proof target: <path>'", "PACKET.md").group(1)
    resolved = _validate_proof_target(base, target, packet, prompt, evidence)
    try:
        token = last_line(resolved.read_text(encoding="utf-8"))
    except UnicodeDecodeError:
        raise PacketError(f"proof target {target!r} is not UTF-8 text") from None
    if not token:
        raise PacketError(f"proof target {target!r} has no non-empty line")
    r_lines = prompt_text.splitlines()
    require = _one(r_lines, r"^RESULT_REQUIRE:\s*(\S.*?)\s*$", "'RESULT_REQUIRE: <keyword>'", "PROMPT.md").group(1)
    if any(re.match(r"^RESULT_REQUIRE:", line) for line in p_lines):
        raise PacketError("PACKET.md must not declare RESULT_REQUIRE; the schema lives in PROMPT.md")
    unexpected = []
    for entry in sorted(base.iterdir(), key=lambda p: p.name):
        name = entry.name
        if name in PACKET_FILES or name in PACKET_DIRS:
            continue
        if allow_runtime and name in PRELAUNCH_RUNTIME_FILES and entry.is_file():
            continue
        unexpected.append(f"{name}/" if entry.is_dir() else name)
    if unexpected:
        raise PacketError(
            "unexpected entries in BASE are not staged into .packet "
            f"(only PACKET.md, PROMPT.md and evidence/ are snapshotted): {_fmt_list(unexpected)}; "
            "move staged files under evidence/ or remove them"
        )
    _check_packet_references(base, packet_text)
    return Contract(require, target, token)


def last_line(text: str) -> str:
    for line in reversed(text.splitlines()):
        if line.strip():
            return line.strip()
    return ""


def _heading_re(keyword: str) -> re.Pattern:
    # `### 1) VERDICT`, `**1) Verdict**`, `VERDICT:`, `1) Verdict (≤80 words)`.
    # The keyword must end the heading or be followed by heading punctuation,
    # so a prose line such as "Verdict is uncertain" does not count.
    return re.compile(
        r"^\s*(?:[-+*]\s+)?(?:#+\s*)?(?:[*_]+)?(?:\d+[.)]\s*)?(?:[*_]+)?"
        + re.escape(keyword)
        + r"(?:\s*$|\s*[:(—–-]|\s*[*_#]+\s*$|[*_]+[:\s])",
        re.IGNORECASE,
    )


PROOF_LINE = re.compile(r"^\s*(?:[-+*]\s+)?(?:[#*_]+\s*)?(?:\d+[.)]\s*)?(?:[*_]+)?PROOF(?:[*_]+)?\s*(?::\s*(.*))?$", re.I)


def _proof(lines: list[str]) -> str | None:
    # The last PROOF line decides: findings may quote PROOF lines.
    for i in reversed(range(len(lines))):
        m = PROOF_LINE.match(lines[i])
        if not m:
            continue
        value = (m.group(1) or "").strip()
        # A closing `**` before the colon is formatting, not the proof value.
        # Treat a formatting-only capture like the two-line PROOF form.
        if not value or not value.strip("`*_ "):
            value = next((l.strip() for l in lines[i + 1:] if l.strip()), "")
            if PROOF_LINE.match(value):
                continue  # a bare PROOF heading over a `PROOF: <token>` line: that line decides
        return value.strip("`*_ ").strip()
    return None


def _substantive(lines: list[str], keyword: str, token: str) -> bool:
    """Some review text beyond the schema scaffolding (heading keyword, PROOF,
    token, marker). Text on the heading line itself counts."""
    body = " ".join(l for l in (x.strip() for x in lines)
                    if l and not PROOF_LINE.match(l) and l not in (COMPLETE, INVALID))
    body = body.replace(token, " ")
    body = re.sub(re.escape(keyword), " ", body, flags=re.I)
    return len(re.sub(r"[\W\d_]+", "", body)) >= 12


def check(text: str, contract: Contract) -> tuple[str, list[str]]:
    """Return (status, problems). status is done | invalid."""
    lines = text.splitlines()
    marker = last_line(text)
    if marker == INVALID:
        return "invalid", ["peer declared RESULT_INVALID"]
    problems = []
    if marker != COMPLETE:
        problems.append(f"last line is not {COMPLETE}")
    heading = _heading_re(contract.require)
    if not any(heading.match(l) for l in lines):
        problems.append(f"missing required heading: {contract.require}")
    if not _substantive(lines, contract.require, contract.token):
        problems.append("no review text besides the heading, PROOF and marker")
    proof = _proof(lines)
    if proof is None:
        problems.append("missing PROOF line")
    elif proof != contract.token:
        problems.append("PROOF does not match the proof target's last line")
    return ("invalid" if problems else "done"), problems


_NEUTRALITY_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("confirmational framing", re.compile(r"\b(?:please\s+)?confirm\s+that\b", re.IGNORECASE)),
    ("leading agreement prompt", re.compile(r"\b(?:do\s+you\s+)?agree\s+(?:that|with\s+(?:our|this))\b", re.IGNORECASE)),
    ("presupposed conclusion", re.compile(
        r"\b(?:obviously|clearly|undoubtedly|evidently)\s+"
        r"(?:buggy|broken|wrong|correct|safe|optimal|sound|better|worse|flawed)\b",
        re.IGNORECASE,
    )),
    ("leading proof demand", re.compile(r"\bprove\s+that\b", re.IGNORECASE)),
    ("self-ratifying framing", re.compile(
        r"\b(?:our|this)\s+(?:fix|patch|design|solution|change|approach)\s+"
        r"(?:correctly|properly|safely|cleanly|fully)\s+"
        r"(?:handles|fixes|solves|prevents|addresses|eliminates)\b",
        re.IGNORECASE,
    )),
    ("confirmational verification", re.compile(
        r"\bverify\s+that\s+(?:our|this)\s+(?:fix|patch|design|solution|change)\s+"
        r"(?:is\s+)?(?:correct|safe|sound|complete)\b",
        re.IGNORECASE,
    )),
    ("loaded tag question", re.compile(r"\bisn['’]t\s+it\s+(?:true|clear|obvious|better|safer)\b", re.IGNORECASE)),
)


def lint_packet_neutrality(packet_text: str) -> list[str]:
    """Return non-blocking warnings for leading/confirmational phrasing in PACKET.md prose.

    Fenced code blocks and inline code spans are stripped before scanning so
    quoted code, tests, or log snippets do not produce false positives.
    """
    warnings: list[str] = []
    seen: set[tuple[int, str]] = set()
    # Preserve line numbering while skipping fenced code blocks.
    fence_char = ""
    fence_len = 0
    fence_quote = 0
    for lineno, line in enumerate(packet_text.splitlines(), start=1):
        stripped = line
        quote = 0
        while True:
            m = re.match(r"^[ ]{0,3}>[ ]?", stripped)
            if not m:
                break
            quote += 1
            stripped = stripped[m.end():]
        if fence_char:
            if fence_quote and quote < fence_quote:
                fence_char = ""
                fence_len = 0
                fence_quote = 0
            else:
                close = re.match(r"^[ ]{0,3}(`{3,}|~{3,})[ \t]*$", stripped)
                if close and close.group(1)[0] == fence_char and len(close.group(1)) >= fence_len:
                    fence_char = ""
                    fence_len = 0
                    fence_quote = 0
                continue
        open_m = re.match(r"^[ ]{0,3}(`{3,}|~{3,})(.*)$", stripped)
        if open_m:
            marker, info = open_m.group(1), open_m.group(2)
            if marker[0] == "~" or "`" not in info:
                fence_char = marker[0]
                fence_len = len(marker)
                fence_quote = quote
                continue
        prose = _INLINE_CODE_RE.sub(" ", stripped)
        for label, pattern in _NEUTRALITY_PATTERNS:
            hit = pattern.search(prose)
            if hit:
                key = (lineno, label)
                if key not in seen:
                    seen.add(key)
                    warnings.append(
                        f"line {lineno}: {label} ({hit.group(0)!r}); frame as an open, neutral audit question"
                    )
    return warnings


_SEVERITY_ALIASES = {
    "critical": "critical",
    "crit": "critical",
    "blocker": "critical",
    "p0": "critical",
    "high": "high",
    "severe": "high",
    "major": "high",
    "p1": "high",
    "medium": "medium",
    "med": "medium",
    "moderate": "medium",
    "p2": "medium",
    "low": "low",
    "minor": "low",
    "p3": "low",
    "info": "info",
    "informational": "info",
    "nit": "info",
    "note": "info",
}


def _normalize_severity(raw) -> str:
    if not isinstance(raw, str):
        return "unknown"
    return _SEVERITY_ALIASES.get(raw.strip().lower(), "unknown")


def _normalize_finding(item: dict) -> dict | None:
    if not isinstance(item, dict):
        return None
    claim = item.get("claim")
    if not isinstance(claim, str) or not claim.strip():
        return None
    return {
        "id": str(item.get("id") or "").strip(),
        "severity": _normalize_severity(item.get("severity")),
        "location": str(item.get("location") or "").strip(),
        "claim": claim.strip(),
        "evidence": str(item.get("evidence") or "").strip(),
    }


def fenced_blocks(text: str, languages: tuple[str, ...], *, strict: bool = False) -> list[str]:
    """Read top-level code blocks, skipping examples inside unrelated fences."""
    blocks: list[str] = []
    fence_char = ""
    fence_len = 0
    capture = False
    buf: list[str] = []
    for line in text.splitlines():
        if fence_char:
            close = re.match(r"^[ ]{0,3}(`{3,}|~{3,})[ \t]*$", line)
            if close and close.group(1)[0] == fence_char and len(close.group(1)) >= fence_len:
                if capture:
                    blocks.append("\n".join(buf))
                fence_char = ""
                fence_len = 0
                capture = False
                buf = []
                continue
            if capture:
                buf.append(line)
            continue
        open_m = re.match(r"^[ ]{0,3}(`{3,}|~{3,})[ \t]*([^\s`]*)(.*)$", line)
        if open_m:
            marker, lang, rest = open_m.group(1), open_m.group(2), open_m.group(3)
            if marker[0] == "~" or "`" not in (lang + rest):
                fence_char = marker[0]
                fence_len = len(marker)
                capture = lang.lower() in languages
                if strict and capture and rest.strip():
                    raise ValueError(f"malformed fence info for {lang}")
                buf = []
    if strict and capture:
        raise ValueError("unterminated code fence")
    return blocks


def extract_findings(text: str) -> list[dict]:
    """Extract optional structured findings from fenced `xcheck-findings` blocks.

    Supports both JSON arrays/objects and JSONL lines inside ```` ```xcheck-findings ````
    or ```` ```xcheck-findings-jsonl ```` fences. Malformed entries are ignored
    gracefully so prose-only or partially formatted answers never fail.
    """
    blocks = fenced_blocks(text, ("xcheck-findings", "xcheck-findings-jsonl"))
    findings: list[dict] = []
    for block in blocks:
        raw = block.strip()
        if not raw:
            continue
        parsed_items: list[dict] = []
        try:
            obj = json.loads(raw)
        except ValueError:
            for raw_line in raw.splitlines():
                s = raw_line.strip()
                if not s:
                    continue
                try:
                    entry = json.loads(s)
                except ValueError:
                    continue
                if isinstance(entry, dict):
                    parsed_items.append(entry)
        else:
            if isinstance(obj, list):
                parsed_items.extend(x for x in obj if isinstance(x, dict))
            elif isinstance(obj, dict):
                if isinstance(obj.get("findings"), list):
                    parsed_items.extend(x for x in obj["findings"] if isinstance(x, dict))
                else:
                    parsed_items.append(obj)
        for item in parsed_items:
            norm = _normalize_finding(item)
            if norm is not None:
                findings.append(norm)
    return findings
