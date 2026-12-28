from __future__ import annotations

import logging
import threading
import time
from copy import deepcopy
from typing import Any

from . import config
from .llm import LLMError, LLMNotReady
from .notes import (
    align_section_timestamps,
    apply_final,
    clean_text,
    fallback_finalize,
    format_ts,
    merge_live_delta,
)


log = logging.getLogger("study.notes")


LIVE_SYSTEM = """你是「随堂记」的学习助教。你会收到课程标题、已有小节标题、已经整理过的上下文，以及一小段新增逐字稿。
你的任务：只根据新增逐字稿，把这个片段整理成可复习的逐字稿笔记。绝不能添加讲师没有说过的内容；不清楚的地方写“（待核对）”，不要猜。

规则：
1. summary：用 1–2 句话概括“目前这节课”，只基于已经讲过的内容，不要预告没讲到的知识。
2. heading：4–14 个字的小节标题。若新增内容仍属于当前小节的主题，即使出现了新的例子、术语或解释，也直接原样复用“最近小节标题”；只有进入明显不同的主题（例如从原理转向调参、从步骤转向局限）时才新建标题。一个标题通常覆盖约 25–60 秒的讲解，不要每段都换标题，也不要把整节课都归成一节。
3. points：2–5 条完整、具体的要点，每条尽量不超过 50 字。删除口头禅、重复话和“大家好”；保留关键数字、因果关系、例子、步骤和结论。不要只写“讲了什么主题”，要写清楚具体内容。
4. terms：只列本片段逐字稿中真正出现的重要术语，0–3 个，每个解释不超过 40 字；没有就给空数组。不要因为提示词里出现了某个词就把它列进来。
5. question / answer：最多 1 道可以只靠本片段回答的自测题；没有合适的问题就都返回空字符串。
6. 用简体中文整理，英文术语保留原文；不能输出 Markdown 代码块。

只输出一个 JSON 对象，字段必须为：summary, heading, points, terms, question, answer。"""


LIVE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "heading": {"type": "string"},
        "points": {"type": "array", "items": {"type": "string"}},
        "terms": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "term": {"type": "string"},
                    "definition": {"type": "string"},
                },
                "required": ["term", "definition"],
            },
        },
        "question": {"type": "string"},
        "answer": {"type": "string"},
    },
    "required": ["summary", "heading", "points", "terms", "question", "answer"],
}


FINAL_SYSTEM = """你是「随堂记」的课程整理助手。请把一节课的逐字稿（可能附有实时草稿）整理成一份可靠、适合复习的学习文档。
只允许使用输入内容，不得补充外部知识，不得编造。合并重复内容，保留重要定义、公式/例子、步骤、结论和易错点。
如果输入包含完整逐字稿：必须通读全文，覆盖开头、主体和结尾的所有主要知识点；按主题划分 2–6 个按时序排列的小节（短课至少 2–3 节，长课不少于 4 节），不要漏掉后半段，也不要把整节课挤成一节。如果只提供了实时草稿，则忠实整理草稿，不要补写草稿里没有的内容。
你只能输出一个 JSON 对象，字段和类型如下：
- title：8–22 字、准确概括本课的标题。
- summary：2–4 句话的课程概览，讲清主题、核心收获，不写空话。
- sections：按时间顺序的小节数组。每节包含：
  heading（4–18 字）、start 和 end（数字，单位为秒，必须来自输入里的时间范围）、
  points（3–6 条完整、具体、可复习的要点，每条不超过 60 字）。不要丢掉草稿里的重要内容。
- terms：关键术语数组，每项含 term 和 definition（不超过 70 字）。只列逐字稿中真正出现的重要术语，最多 12 个；提示词里给了但讲解中没有提到的词不要列入。
- quiz：3–5 道互不重复的自测题，每项含 question 和 answer（答案完整但简洁），覆盖不同的要点，不要反复问同一个知识点。
- pitfalls：0–4 条本课相关的易错点或提醒。
- uncertain：0–3 条听写/数字/专有名词等需要回看原视频核对的点；没有就返回空数组。
若逐字稿与实时草稿冲突，以逐字稿为准；若只给了实时草稿，则忠实整理草稿，不要补充未出现的信息。
不要补充讲师没有说过的建议、评价或延伸知识。
只输出 JSON 对象，不要 Markdown 代码块或解释。"""


FINAL_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "summary": {"type": "string"},
        "sections": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "heading": {"type": "string"},
                    "start": {"type": "number"},
                    "end": {"type": "number"},
                    "points": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["heading", "start", "end", "points"],
            },
        },
        "terms": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "term": {"type": "string"},
                    "definition": {"type": "string"},
                },
                "required": ["term", "definition"],
            },
        },
        "quiz": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "question": {"type": "string"},
                    "answer": {"type": "string"},
                },
                "required": ["question", "answer"],
            },
        },
        "pitfalls": {"type": "array", "items": {"type": "string"}},
        "uncertain": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["title", "summary", "sections", "terms", "quiz", "pitfalls", "uncertain"],
}


def _compact_json(value: Any) -> str:
    import json

    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _line(seg: dict[str, Any]) -> str:
    return f"[{format_ts(seg.get('start'))}] {str(seg.get('text') or '').strip()}"


def _live_messages(
    *,
    title: str,
    hint: str,
    language: str,
    sections: list[dict[str, Any]],
    context: list[dict[str, Any]],
    new_segments: list[dict[str, Any]],
) -> list[dict[str, str]]:
    heads = [str(s.get("heading") or "") for s in sections if s.get("heading")]
    # Recent headings are enough to encourage continuation without bloating the prompt.
    head_text = "\n".join(f"- {h}" for h in heads[-10:]) or "（还没有小节）"
    last_heading = heads[-1] if heads else "（还没有小节）"
    ctx = "\n".join(_line(s) for s in context[-4:]) or "（无）"
    new_lines = "\n".join(_line(s) for s in new_segments)
    user = (
        f"课程标题：{title}\n"
        f"课程语言：{language}\n"
        f"讲师提示词（主题/术语，可能为空）：{hint or '（无）'}\n\n"
        f"已有小节标题（按时间顺序）：\n{head_text}\n"
        f"最近的小节标题：{last_heading}\n\n"
        f"衔接上下文（已整理过，仅供理解指代，不要重复记录）：\n{ctx}\n\n"
        f"需要整理的新增逐字稿：\n{new_lines}\n\n"
        "现在只处理“需要整理的新增逐字稿”，返回符合要求的 JSON。"
    )
    return [
        {"role": "system", "content": LIVE_SYSTEM},
        {"role": "user", "content": user},
    ]


def _validate_live_delta(delta: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(delta, dict):
        raise LLMError("整理结果不是 JSON 对象")
    heading = clean_text(delta.get("heading"), 60)
    points = delta.get("points")
    if isinstance(points, str):
        points = [points]
    points = [clean_text(p, 260) for p in points if clean_text(p, 260)] if isinstance(points, list) else []
    if not points:
        raise LLMError("整理结果缺少 points 要点")
    summary = clean_text(delta.get("summary"), 260)
    terms = delta.get("terms") if isinstance(delta.get("terms"), list) else []
    clean_terms: list[dict[str, str]] = []
    for item in terms[:4]:
        if isinstance(item, dict):
            t = clean_text(item.get("term"), 80)
            d = clean_text(item.get("definition"), 240)
            if t and d:
                clean_terms.append({"term": t, "definition": d})
    return {
        "summary": summary,
        "heading": heading or "要点记录",
        "points": points[:5],
        "terms": clean_terms,
        "question": clean_text(delta.get("question"), 240),
        "answer": clean_text(delta.get("answer"), 500),
    }


class LiveNoteWorker:
    """Turn committed ASR segments into a rolling outline in the background."""

    MIN_CHARS = 86
    MIN_SPAN = 18.0
    MAX_WAIT_WITHOUT_LLM = 0.5

    def __init__(self, session: Any, llm: Any) -> None:
        self.session = session
        self.llm = llm
        self.cursor = 0
        self.covered_until = 0.0
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="note-writer", daemon=True)
        self.calls = 0
        self.failures = 0
        self.fatal = False

    def start(self) -> None:
        self._thread.start()

    def stop(self, timeout: float = 25.0) -> bool:
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join(timeout=timeout)
        return not self._thread.is_alive()

    @property
    def stopped(self) -> bool:
        return self._stop.is_set()

    def _run(self) -> None:
        try:
            self._loop()
        except Exception:
            log.exception("live note worker crashed")
            self.fatal = True
            try:
                self.session.note_status("error", "实时整理线程出错，逐字稿仍在保存。")
            except Exception:
                pass

    def _loop(self) -> None:
        while not self._stop.is_set():
            state = self.session.note_state()
            segments = state["segments"]
            if len(segments) <= self.cursor:
                self._stop.wait(0.18)
                continue

            new = segments[self.cursor :]
            chars = sum(len(str(s.get("text") or "")) for s in new)
            span = float(new[-1].get("end") or 0) - self.covered_until
            idle = float(state.get("idle_seconds") or 0)
            if not (
                chars >= self.MIN_CHARS
                or (chars >= 25 and span >= self.MIN_SPAN)
            ):
                self._stop.wait(0.18)
                continue

            if not self.llm.is_ready():
                # Do not lose the text; it stays in the transcript and will be
                # caught up when the local model finishes loading.
                self._stop.wait(self.MAX_WAIT_WITHOUT_LLM)
                continue

            context = segments[max(0, self.cursor - 3) : self.cursor]
            notes = state["notes"]
            messages = _live_messages(
                title=state["title"],
                hint=state["hint"],
                language=state["language"],
                sections=notes.get("sections") or [],
                context=context,
                new_segments=new,
            )
            try:
                raw = self.llm.chat_json(
                    name="live_study_delta",
                    schema=LIVE_SCHEMA,
                    messages=messages,
                    max_tokens=520,
                    temperature=0.2,
                )
                delta = _validate_live_delta(raw)
            except (LLMNotReady, LLMError) as exc:
                self.failures += 1
                self.session.note_status(
                    "retrying", f"正在重试整理：{str(exc)[:120]}"
                )
                self._stop.wait(min(2.0 + 2.0 * self.failures, 10.0))
                continue
            except Exception as exc:
                self.failures += 1
                log.exception("unexpected sync failure")
                self.session.note_status("retrying", f"整理失败：{str(exc)[:120]}")
                self._stop.wait(min(2.0 + 2.0 * self.failures, 10.0))
                continue

            if self._stop.is_set():
                # The session is finalizing; avoid racing with the final call.
                return
            new_notes = merge_live_delta(
                notes,
                delta,
                float(new[0].get("start") or 0),
                float(new[-1].get("end") or 0),
            )
            self.session.apply_live_notes(new_notes, len(segments))
            self.cursor = len(segments)
            self.covered_until = float(new[-1].get("end") or self.covered_until)
            self.calls += 1
            self.failures = 0


def _final_content(
    snapshot: dict[str, Any],
    *,
    max_user_chars: int = 6400,
) -> tuple[str, bool, str]:
    """Build the user content for finalization.

    Returns (user_content, used_full_transcript, mode_note).
    """
    notes = snapshot.get("notes") or {}
    segments = snapshot.get("segments") or []
    transcript = "\n".join(_line(s) for s in segments)
    draft = {
        "summary": notes.get("summary") or "",
        "sections": [
            {
                "heading": s.get("heading") or "",
                "start": s.get("start"),
                "end": s.get("end"),
                "points": s.get("points") or [],
            }
            for s in (notes.get("sections") or [])
        ],
        "terms": notes.get("terms") or [],
    }
    draft_text = _compact_json(draft)
    meta = (
        f"课程标题：{snapshot.get('title') or '未命名课程'}\n"
        f"课程语言：{snapshot.get('language') or 'zh'}\n"
        f"总时长：{format_ts(snapshot.get('audio_seconds') or 0)}\n"
        f"讲师提示词：{snapshot.get('hint') or '（无）'}\n\n"
    )
    budget = max(900, max_user_chars - len(meta) - 360)

    transcript_header = (
        "\n\n【完整逐字稿（含时间；这是主要依据）】\n"
    )
    transcript_footer = "\n\n请通读整段逐字稿，直接输出定稿 JSON。start/end 必须是数字（秒）。"
    if transcript and len(meta) + len(transcript_header) + len(transcript) + len(transcript_footer) <= max_user_chars:
        user = (
            meta + transcript_header + transcript + transcript_footer
        )
        return user, True, "transcript-only"

    if len(draft_text) <= budget:
        user = (
            meta
            + "【实时草稿】\n"
            + draft_text
            + "\n\n这次逐字稿较长，未放入。请只依据这份实时草稿做忠实整理，覆盖草稿里的全部小节和重要要点，保留其中的时间范围，不要补充草稿没有讲到的外部知识。"
            + "\n\n请输出定稿 JSON。start/end 必须是数字（秒）。"
        )
        return user, False, "draft-only"

    return "", False, "too-large"


def _wait_llm_ready(llm: Any, timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if llm.is_ready():
            return True
        info = llm.status_info()
        if info.get("status") in ("error", "missing"):
            return False
        time.sleep(0.4)
    return llm.is_ready()


def finalize_notes(session: Any, llm: Any, timeout_wait: float = 25.0) -> dict[str, Any]:
    """Produce the polished final notes.

    Returns {"notes": dict, "suggested_title": str | None, "warning": str | None}.
    This function is called from the finalizer thread, never from an API handler.
    """
    snapshot = session.export_snapshot()
    notes = snapshot.get("notes") or {}
    segments = snapshot.get("segments") or []
    duration = max(
        float(snapshot.get("audio_seconds") or 0),
        max((float(s.get("end") or 0) for s in segments), default=0.0),
    )

    if not segments:
        out = fallback_finalize(notes, segments, "未识别到讲解内容，请确认视频有声音且播放设备与所选设备一致。")
        out["uncertain"] = list(dict.fromkeys((out.get("uncertain") or []) + ["未识别到讲解内容，无法生成课程要点。"]))
        return {"notes": out, "suggested_title": None, "warning": "未识别到讲解内容"}

    if not _wait_llm_ready(llm, timeout_wait):
        info = llm.status_info()
        reason = "本地整理模型尚未就绪" if info.get("status") in ("starting", "idle") else info.get("message") or "本地整理模型不可用"
        out = fallback_finalize(notes, segments, reason)
        return {"notes": out, "suggested_title": None, "warning": reason}

    user, used_full, mode = _final_content(snapshot)
    if mode == "too-large" or not user:
        out = copy_existing_final(notes, "内容较长，已保留实时整理稿；没有再次送入模型做整篇润色。")
        return {
            "notes": out,
            "suggested_title": None,
            "warning": "内容较长，已保留实时整理稿",
        }
    try:
        parsed = llm.chat_json(
            name="final_study_document",
            schema=FINAL_SCHEMA,
            messages=[
                {"role": "system", "content": FINAL_SYSTEM},
                {"role": "user", "content": user},
            ],
            max_tokens=1450,
            temperature=0.2,
        )
        if not isinstance(parsed.get("sections"), list) or not parsed.get("sections"):
            raise LLMError("定稿结果没有 sections")
        # The model's wording is useful, its arithmetic is not. Override its
        # guessed seconds with server-side transcript alignment first.
        dict_sections = [
            (idx, sec)
            for idx, sec in enumerate(parsed["sections"])
            if isinstance(sec, dict)
        ]
        if dict_sections:
            aligned = align_section_timestamps(
                [sec for _, sec in dict_sections], segments
            )
            for (idx, sec), (a_start, a_end) in zip(dict_sections, aligned):
                sec["start"] = a_start
                sec["end"] = a_end
        new_notes, suggested_title = apply_final(notes, parsed, duration)
        if dict_sections:
            covered = sum(max(0.0, float(b) - float(a)) for a, b in aligned)
            total_span = max(
                float(segments[-1].get("end") or 0)
                - float(segments[0].get("start") or 0),
                0.0,
            )
            if total_span > 20 and covered / total_span < 0.8:
                warning_line = "部分逐字稿未能归入分节笔记，建议回看逐字稿或原视频补全。"
                if warning_line not in (new_notes.get("uncertain") or []):
                    new_notes.setdefault("uncertain", []).append(warning_line)
        return {"notes": new_notes, "suggested_title": suggested_title, "warning": None}
    except Exception as exc:
        reason = f"{type(exc).__name__}: {str(exc)[:160]}"
        log.exception("finalization failed")
        out = fallback_finalize(notes, segments, reason)
        return {"notes": out, "suggested_title": None, "warning": "使用规则摘要完成定稿"}


def copy_existing_final(notes: dict[str, Any], uncertain_note: str = "") -> dict[str, Any]:
    out = deepcopy(notes)
    out["finalized"] = True
    out["updated_at"] = time.time()
    if uncertain_note:
        lst = list(out.get("uncertain") or [])
        if uncertain_note not in lst:
            lst.append(uncertain_note)
        out["uncertain"] = lst
    return out
