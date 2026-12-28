from __future__ import annotations

import copy
import math
import re
import time
from difflib import SequenceMatcher
from typing import Any


_PUNCT_RE = re.compile(r"[\s\u3000，。！？、；：,.!?;:'\"“”‘’（）()\[\]【】《》<>—\-_/\\|]+")
_CJK_RE = re.compile(r"[\u3400-\u9fff]")


def clean_text(value: Any, limit: int = 500) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        value = str(value)
    value = " ".join(value.replace("\r", " ").replace("\n", " ").split())
    return value[:limit].strip()


def text_key(value: str) -> str:
    return _PUNCT_RE.sub("", value or "").lower()


def tidy_transcript(text: str) -> str:
    """Use Chinese punctuation around CJK text (Whisper often emits ASCII ,)."""
    text = " ".join(str(text or "").split())
    if not text or not _CJK_RE.search(text):
        return text
    text = re.sub(r"(?<=[\u3400-\u9fff])\s*,\s*", "，", text)
    text = re.sub(r"(?<=[\u3400-\u9fff])\s*;\s*", "；", text)
    text = re.sub(r"(?<=[\u3400-\u9fff])\s*:\s*", "：", text)
    text = re.sub(r"(?<=[\u3400-\u9fff])\s*\?\s*", "？", text)
    text = re.sub(r"(?<=[\u3400-\u9fff])\s*!\s*", "！", text)
    return text


def _semantic_tokens(text: str) -> set[str]:
    """Cheap CJK character n-grams + Latin/number tokens for alignment."""
    text = (text or "").lower()
    tokens: set[str] = set()
    for match in re.finditer(r"[a-z0-9]+(?:\.[0-9]+)?|[\u3400-\u9fff]+", text):
        part = match.group(0)
        if _CJK_RE.match(part):
            if len(part) == 1:
                tokens.add(part)
            else:
                tokens.update(part[i : i + 2] for i in range(len(part) - 1))
                if len(part) >= 3:
                    tokens.update(part[i : i + 3] for i in range(len(part) - 2))
        else:
            tokens.add(part)
    return tokens


def align_section_timestamps(
    sections: list[dict[str, Any]],
    segments: list[dict[str, Any]],
    *,
    penalty: float = 0.015,
) -> list[tuple[float, float]]:
    """Assign each final section a real time range from the transcript.

    A small LLM frequently writes plausible-looking but invented timestamps.
    Here the server aligns the finished section wording against ASR segments
    (weighted CJK n-gram overlap) and returns a contiguous, chronological
    partition of the transcript. This keeps the study document's timestamps
    trustworthy without asking the model to count seconds.
    """
    k = len(sections)
    if k == 0:
        return []
    if not segments:
        return [
            (float(s.get("start") or 0), float(s.get("end") or 0)) for s in sections
        ]
    duration_start = float(segments[0].get("start") or 0)
    duration_end = float(segments[-1].get("end") or duration_start)
    total_duration = max(0.0, duration_end - duration_start)

    # Collapse very large transcriptions into at most 400 units so the DP
    # stays cheap even for multi-hour sessions.
    units: list[dict[str, Any]] = []
    unit_size = max(1, math.ceil(len(segments) / 400))
    for i in range(0, len(segments), unit_size):
        group = segments[i : i + unit_size]
        units.append(
            {
                "text": " ".join(str(s.get("text") or "") for s in group),
                "start": float(group[0].get("start") or 0),
                "end": float(group[-1].get("end") or 0),
            }
        )
    n = len(units)
    if k > n:
        return [
            (
                round(duration_start + total_duration * i / k, 2),
                round(duration_start + total_duration * (i + 1) / k, 2),
            )
            for i in range(k)
        ]

    unit_tokens = [_semantic_tokens(str(u.get("text") or "")) for u in units]
    section_tokens: list[set[str]] = []
    for sec in sections:
        pieces = [str(sec.get("heading") or "")]
        pts = sec.get("points") or sec.get("key_points") or []
        if isinstance(pts, list):
            pieces.extend(str(p) for p in pts)
        section_tokens.append(_semantic_tokens(" ".join(pieces)))

    df: dict[str, int] = {}
    tok_units: dict[str, list[int]] = {}
    for i, toks in enumerate(unit_tokens):
        for tok in toks:
            df[tok] = df.get(tok, 0) + 1
            tok_units.setdefault(tok, []).append(i)

    weights = {
        tok: math.log((n + 1) / (count + 0.5)) + 0.15
        for tok, count in df.items()
    }
    rows: list[list[float]] = []
    for toks in section_tokens:
        row = [0.0] * n
        for tok in toks:
            w = weights.get(tok)
            if not w:
                continue
            for idx in tok_units.get(tok, ()):
                row[idx] += w
        norm = math.sqrt(sum(v * v for v in row))
        rows.append([v / norm for v in row] if norm > 1e-12 else row)

    # Weighted interval DP: choose k nonempty consecutive groups (one per
    # section) that line up with the wording. Units with no lexical match can
    # be skipped, so a section is not falsely stretched to cover content the
    # model left out. This trades full coverage for honest time ranges.
    prefix: list[list[float]] = []
    for row in rows:
        p = [0.0] * (n + 1)
        for i, v in enumerate(row):
            p[i + 1] = p[i] + v
        prefix.append(p)
    neg = float("-inf")
    dp = [[neg] * (n + 1) for _ in range(k + 1)]
    back = [[-1] * (n + 1) for _ in range(k + 1)]
    for i in range(n + 1):
        dp[0][i] = 0.0  # leading transcript units may be skipped
    # Small cost per assigned unit: irrelevant tails are skipped when their
    # similarity does not pay for the penalty. Callers can make this stricter.
    for j in range(1, k + 1):
        p = prefix[j - 1]
        for i in range(1, n + 1):
            # Option A: skip unit i-1 entirely.
            best = dp[j][i - 1]
            best_h = -2
            # Option B: make units h .. i-1 the j-th section's evidence.
            for h in range(0, i):
                prev = dp[j - 1][h]
                if prev == neg:
                    continue
                score = prev + p[i] - p[h] - penalty * (i - h)
                if score > best:
                    best = score
                    best_h = h
            dp[j][i] = best
            back[j][i] = best_h
    if dp[k][n] == neg or dp[k][n] <= 1e-9:
        # No usable lexical overlap: fall back to evenly spread ranges.
        return [
            (
                round(duration_start + total_duration * i / k, 2),
                round(duration_start + total_duration * (i + 1) / k, 2),
            )
            for i in range(k)
        ]

    bounds: list[tuple[int, int]] = []
    i = n
    for j in range(k, 0, -1):
        while i > 0 and back[j][i] == -2:
            i -= 1
        h = back[j][i] if i > 0 else -1
        if h < 0:
            # Should be unreachable for k <= n; be conservative if it happens.
            return [
                (
                    round(duration_start + total_duration * idx / k, 2),
                    round(duration_start + total_duration * (idx + 1) / k, 2),
                )
                for idx in range(k)
            ]
        bounds.append((h, i))
        i = h
    bounds.reverse()
    out: list[tuple[float, float]] = []
    for a, b in bounds:
        out.append((round(float(units[a]["start"]), 2), round(float(units[b - 1]["end"]), 2)))
    return out


def _similar(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    return SequenceMatcher(None, text_key(a), text_key(b)).ratio()


def format_ts(seconds: float | int | None) -> str:
    try:
        total = max(0, int(float(seconds or 0)))
    except Exception:
        total = 0
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def empty_notes() -> dict[str, Any]:
    return {
        "summary": "",
        "sections": [],
        "terms": [],
        "questions": [],
        "pitfalls": [],
        "uncertain": [],
        "updates": 0,
        "updated_at": None,
        "finalized": False,
    }


def _add_text(items: list[str], value: str, limit: int | None = None) -> None:
    value = clean_text(value, 400)
    if not value:
        return
    key = text_key(value)
    if not key:
        return
    for old in items:
        if text_key(old) == key:
            return
    items.append(value)
    if limit is not None and len(items) > limit:
        del items[: len(items) - limit]


def _add_term(terms: list[dict[str, str]], term: Any, definition: Any) -> None:
    term = clean_text(term, 80)
    definition = clean_text(definition, 240)
    if not term:
        return
    key = text_key(term)
    for old in terms:
        if text_key(old.get("term", "")) == key:
            if len(definition) > len(old.get("definition", "")):
                old["definition"] = definition
            return
    terms.append({"term": term, "definition": definition})


def _add_question(questions: list[dict[str, str]], question: Any, answer: Any) -> None:
    q = clean_text(question, 240)
    a = clean_text(answer, 500)
    if not q or not a:
        return
    qk = text_key(q)
    for old in questions:
        if text_key(old.get("question", "")) == qk:
            return
    questions.append({"question": q, "answer": a})


def _section_match(sections: list[dict[str, Any]], heading: str) -> int | None:
    key = text_key(heading)
    if not key:
        return None
    for i, sec in enumerate(sections):
        if text_key(sec.get("heading", "")) == key:
            return i
    if sections:
        last = sections[-1]
        last_key = text_key(last.get("heading", ""))
        if last_key and (
            key in last_key
            or last_key in key
            or _similar(last.get("heading", ""), heading) >= 0.84
        ):
            return len(sections) - 1
    return None


def merge_live_delta(
    notes: dict[str, Any], delta: dict[str, Any], start: float, end: float
) -> dict[str, Any]:
    """Merge one small LLM delta into the rolling notes.

    Timestamps are always assigned by the server from ASR segments; the model
    only supplies wording and structure.
    """
    out = copy.deepcopy(notes)
    out.setdefault("sections", [])
    out.setdefault("terms", [])
    out.setdefault("questions", [])
    out.setdefault("pitfalls", [])
    out.setdefault("uncertain", [])

    summary = clean_text(delta.get("summary"), 220)
    if summary:
        out["summary"] = summary

    heading = clean_text(delta.get("heading"), 60) or "要点记录"
    points: list[str] = []
    raw_points = delta.get("points")
    if isinstance(raw_points, str):
        raw_points = [raw_points]
    if isinstance(raw_points, list):
        for p in raw_points[:6]:
            p = clean_text(p, 240)
            if p:
                points.append(p)

    idx = _section_match(out["sections"], heading)
    if idx is None:
        out["sections"].append(
            {
                "heading": heading,
                "start": float(max(0.0, start)),
                "end": float(max(start, end)),
                "points": [],
            }
        )
        idx = len(out["sections"]) - 1
    sec = out["sections"][idx]
    sec["start"] = float(min(sec.get("start", start), max(0.0, start)))
    sec["end"] = float(max(sec.get("end", end), end))
    for p in points:
        _add_text(sec["points"], p, limit=24)

    raw_terms = delta.get("terms")
    if isinstance(raw_terms, list):
        for item in raw_terms[:4]:
            if isinstance(item, dict):
                _add_term(out["terms"], item.get("term"), item.get("definition"))
            elif isinstance(item, str) and "：" in item:
                a, b = item.split("：", 1)
                _add_term(out["terms"], a, b)

    q = delta.get("question")
    a = delta.get("answer", "")
    if isinstance(q, dict):
        a = q.get("answer", a)
        q = q.get("question", "")
    _add_question(out["questions"], q, a)
    if len(out["terms"]) > 36:
        del out["terms"][: len(out["terms"]) - 36]
    if len(out["questions"]) > 20:
        del out["questions"][: len(out["questions"]) - 20]

    out["updates"] = int(out.get("updates") or 0) + 1
    out["updated_at"] = time.time()
    return out


def _coerce_float(value: Any, fallback: float) -> float:
    if isinstance(value, str) and ":" in value:
        try:
            parts = [float(x) for x in value.strip().split(":")]
            total = 0.0
            for p in parts:
                total = total * 60 + p
            return total
        except Exception:
            return float(fallback)
    try:
        v = float(value)
        if v == v:  # not NaN
            return v
    except Exception:
        pass
    return float(fallback)


def apply_final(
    existing: dict[str, Any], parsed: dict[str, Any], duration: float
) -> tuple[dict[str, Any], str | None]:
    """Normalise a final LLM document and validate timestamps.

    Returns (notes, suggested_title). Falls back to existing data for any
    field the model omitted.
    """
    out = copy.deepcopy(existing)
    out["sections"] = []
    out["terms"] = []
    out["questions"] = []
    out["pitfalls"] = []
    out["uncertain"] = []
    duration = max(0.0, float(duration or 0.0))
    max_time = max(duration + 2.0, 1.0)

    sections_in = parsed.get("sections")
    if isinstance(sections_in, list):
        for item in sections_in:
            if not isinstance(item, dict):
                continue
            heading = clean_text(item.get("heading"), 80) or "要点记录"
            pts = []
            raw_pts = item.get("points") or item.get("key_points") or []
            if isinstance(raw_pts, str):
                raw_pts = [raw_pts]
            if isinstance(raw_pts, list):
                for p in raw_pts[:8]:
                    p = clean_text(p, 300)
                    if p and text_key(p) not in {text_key(x) for x in pts}:
                        pts.append(p)
            if not pts and not heading:
                continue
            start = _coerce_float(item.get("start"), 0.0)
            end = _coerce_float(item.get("end"), start)
            start = max(0.0, min(start, max_time))
            end = max(0.0, min(end, max_time))
            if end < start:
                start, end = end, start
            out["sections"].append(
                {"heading": heading, "start": start, "end": end, "points": pts}
            )

    if not out["sections"]:
        # Keep the live notes rather than losing structure to a bad final JSON.
        out["sections"] = copy.deepcopy(existing.get("sections") or [])

    # A final document should be in time order. Equal/garbled timestamps are
    # replaced by a simple spread over the known duration.
    out["sections"].sort(key=lambda s: (s.get("start", 0), s.get("end", 0)))
    n = len(out["sections"])
    if n:
        prev = 0.0
        for i, sec in enumerate(out["sections"]):
            s = float(sec.get("start", 0))
            e = float(sec.get("end", s))
            if s < prev - 0.5:
                s = prev
            if e <= s:
                e = min(max_time, s + max(1.0, duration / max(1, n)))
            sec["start"], sec["end"] = round(s, 2), round(min(e, max_time), 2)
            prev = e

    terms_in = parsed.get("terms") or parsed.get("glossary") or []
    if isinstance(terms_in, list):
        for item in terms_in[:40]:
            if isinstance(item, dict):
                _add_term(out["terms"], item.get("term"), item.get("definition") or item.get("meaning"))
            elif isinstance(item, str) and "：" in item:
                a, b = item.split("：", 1)
                _add_term(out["terms"], a, b)
    if not out["terms"]:
        out["terms"] = copy.deepcopy(existing.get("terms") or [])

    quiz = parsed.get("quiz") or parsed.get("questions") or []
    if isinstance(quiz, list):
        for item in quiz[:12]:
            if isinstance(item, dict):
                _add_question(out["questions"], item.get("question"), item.get("answer"))
            elif isinstance(item, str) and "\n" in item:
                a, b = item.split("\n", 1)
                _add_question(out["questions"], a, b)
    if not out["questions"]:
        out["questions"] = copy.deepcopy(existing.get("questions") or [])

    pitfalls = parsed.get("pitfalls") or []
    if isinstance(pitfalls, list):
        for p in pitfalls[:8]:
            _add_text(out["pitfalls"], p)
    if not out["pitfalls"]:
        out["pitfalls"] = copy.deepcopy(existing.get("pitfalls") or [])

    uncertain = parsed.get("uncertain") or []
    if isinstance(uncertain, list):
        for p in uncertain[:8]:
            _add_text(out["uncertain"], p)

    summary = clean_text(parsed.get("summary"), 600) or (existing.get("summary") or "")
    out["summary"] = summary
    out["finalized"] = True
    out["updated_at"] = time.time()
    out["updates"] = int(existing.get("updates") or 0) + 1
    title = clean_text(parsed.get("title"), 80) or None
    return out, title


def fallback_finalize(
    notes: dict[str, Any], segments: list[dict[str, Any]], reason: str = ""
) -> dict[str, Any]:
    """Build a basic readable document when no local LLM is available."""
    out = copy.deepcopy(notes)
    if not out.get("sections") and segments:
        blocks: list[list[dict[str, Any]]] = []
        cur: list[dict[str, Any]] = []
        cur_chars = 0
        for seg in segments:
            cur.append(seg)
            cur_chars += len(seg.get("text") or "")
            if cur_chars >= 260:
                blocks.append(cur)
                cur, cur_chars = [], 0
        if cur:
            blocks.append(cur)
        for i, block in enumerate(blocks, 1):
            text = "".join(s.get("text", "") for s in block)
            parts = [p.strip() for p in re.split(r"[。！？!?；;\n]+", text) if p.strip()]
            out.setdefault("sections", []).append(
                {
                    "heading": f"片段 {i}",
                    "start": float(block[0].get("start", 0)),
                    "end": float(block[-1].get("end", 0)),
                    "points": (parts or [text[:180]])[:5],
                }
            )
    if not out.get("summary"):
        joined = "".join(s.get("text", "") for s in segments[:3])
        out["summary"] = (joined[:140] + ("…" if len(joined) > 140 else "")) or "尚未识别到讲解内容。"
    out["finalized"] = True
    out["updated_at"] = time.time()
    if reason:
        out.setdefault("uncertain", []).append(f"整理模型未完成定稿：{reason}")
    return out
