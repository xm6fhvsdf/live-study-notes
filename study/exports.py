from __future__ import annotations

import html
from datetime import datetime
from typing import Any

from . import config
from .notes import format_ts


def _display_date(snapshot: dict[str, Any]) -> str:
    ts = snapshot.get("created_ts")
    if ts:
        try:
            return datetime.fromtimestamp(float(ts)).strftime("%Y-%m-%d %H:%M")
        except Exception:
            pass
    return str(snapshot.get("created_at") or "")


def _duration(snapshot: dict[str, Any]) -> float:
    segments = snapshot.get("segments") or []
    max_audio = float(snapshot.get("audio_seconds") or 0)
    seg_end = max((float(s.get("end") or 0) for s in segments), default=0.0)
    return max(max_audio, seg_end)


def _md_cell(value: Any) -> str:
    return str(value or "").replace("|", "\\|").replace("\n", " ").strip()


def _md_inline(value: Any) -> str:
    return str(value or "").replace("\n", " ").strip()


def render_markdown(snapshot: dict[str, Any]) -> str:
    notes = snapshot.get("notes") or {}
    segments = snapshot.get("segments") or []
    title = snapshot.get("title") or "未命名课程"
    duration = _duration(snapshot)
    source_label = snapshot.get("source_label") or "电脑系统声音"
    lines: list[str] = [f"# {title}", ""]
    lines.append(
        f"> 随堂记 · 本地实时学习文档  \n"
        f"> 日期：{_display_date(snapshot)} · 时长：{format_ts(duration)} · 来源：{source_label}  \n"
        f"> 本机模型：{config.WHISPER_DISPLAY_NAME}（转写）＋ {config.MODEL_DISPLAY_NAME}（整理）"
    )
    lines.append("")
    if not notes.get("finalized"):
        lines.extend(["> **状态：实时草稿，尚未定稿。**", ""])
    if notes.get("summary"):
        lines.extend(["## 一句话概览", "", notes["summary"], ""])

    sections = notes.get("sections") or []
    if sections:
        lines.extend(["## 知识地图", ""])
        for sec in sections:
            lines.append(
                f"- **{format_ts(sec.get('start'))} – {format_ts(sec.get('end'))}**　"
                f"{_md_inline(sec.get('heading'))}"
            )
        lines.append("")
        lines.extend(["## 分节笔记", ""])
        for i, sec in enumerate(sections, 1):
            lines.append(f"### {i}. {_md_inline(sec.get('heading'))}")
            lines.append("")
            lines.append(
                f"`{format_ts(sec.get('start'))} – {format_ts(sec.get('end'))}`"
            )
            lines.append("")
            for p in sec.get("points") or []:
                lines.append(f"- {_md_inline(p)}")
            lines.append("")

    terms = notes.get("terms") or []
    if terms:
        lines.extend(["## 关键术语", "", "| 术语 | 解释 |", "| --- | --- |"])
        for term in terms:
            lines.append(
                f"| **{_md_cell(term.get('term'))}** | {_md_cell(term.get('definition'))} |"
            )
        lines.append("")

    questions = notes.get("questions") or []
    if questions:
        lines.extend(["## 自测题", ""])
        for i, item in enumerate(questions, 1):
            lines.append(f"**{i}. {_md_inline(item.get('question'))}**")
            lines.append("")
            lines.append(f"> 参考答案：{_md_inline(item.get('answer'))}")
            lines.append("")

    pitfalls = notes.get("pitfalls") or []
    if pitfalls:
        lines.extend(["## 易错点", ""])
        for p in pitfalls:
            lines.append(f"- {_md_inline(p)}")
        lines.append("")

    uncertain = notes.get("uncertain") or []
    if uncertain:
        lines.extend(["## 待核对", ""])
        for p in uncertain:
            lines.append(f"- {_md_inline(p)}")
        lines.append("")

    if segments:
        lines.extend(["## 完整逐字稿", ""])
        for seg in segments:
            lines.append(
                f"- `[{format_ts(seg.get('start'))}]` {_md_inline(seg.get('text'))}"
            )
        lines.append("")
    lines.append("---")
    lines.append("")
    lines.append("由随堂记在本机生成。逐字稿由语音识别产生，专有名词、数字和公式建议回看原视频核对。")
    lines.append("")
    return "\n".join(lines)


_EXPORT_CSS = r"""
:root { --paper:#f6f1e6; --card:#fffdf7; --ink:#1d2b28; --muted:#63736d; --line:#ded8c8;
        --jade:#1c675b; --jade-soft:#e2efeb; --coral:#bc6447; --gold:#c49a42; }
* { box-sizing:border-box; }
html { scroll-behavior:smooth; }
body { margin:0; background:var(--paper); color:var(--ink);
       font-family:"Microsoft YaHei","PingFang SC","Noto Sans SC",sans-serif;
       line-height:1.8; -webkit-font-smoothing:antialiased; }
.page { max-width: 880px; margin: 0 auto; padding: 52px 32px 80px; }
.masthead { display:flex; justify-content:space-between; gap:20px; align-items:center;
            padding-bottom:18px; border-bottom:1px solid var(--line); margin-bottom:36px; }
.brand { display:flex; align-items:center; gap:11px; font-weight:800; letter-spacing:.08em; color:var(--jade); }
.brand-mark { width:31px; height:31px; border-radius:10px; background:var(--jade); color:#fff;
              display:inline-flex; align-items:center; justify-content:center; font-size:15px; }
.mast-meta { color:var(--muted); font-size:13px; text-align:right; }
h1 { font-family:"Source Han Serif SC","Songti SC","SimSun",serif; font-size:42px; line-height:1.28;
     margin:0 0 12px; letter-spacing:.01em; }
.subline { color:var(--muted); font-size:14px; margin:0 0 34px; }
.summary { background:var(--jade); color:#fff; padding:27px 31px; border-radius:7px 22px 7px 22px;
           font-size:19px; line-height:1.75; box-shadow:0 10px 28px rgba(28,103,91,.14); }
.summary .kicker { display:block; font-size:12px; letter-spacing:.18em; opacity:.72; margin-bottom:7px; }
h2 { font-family:"Source Han Serif SC","Songti SC","SimSun",serif; font-size:25px; margin:52px 0 18px;
     display:flex; align-items:center; gap:11px; }
h2::before { content:""; width:5px; height:22px; background:var(--coral); border-radius:2px; }
.map { display:grid; gap:7px; }
.map a { display:flex; gap:14px; text-decoration:none; color:var(--ink); padding:10px 14px;
         border:1px solid transparent; border-radius:8px; }
.map a:hover { border-color:var(--line); background:var(--card); }
.time { color:var(--jade); font-variant-numeric:tabular-nums; font-size:13px; white-space:nowrap;
        font-weight:700; min-width:92px; }
.section { background:var(--card); border:1px solid var(--line); border-radius:5px 17px 5px 17px;
           padding:24px 29px; margin:16px 0; break-inside:avoid; }
.section h3 { font-size:20px; margin:0 0 7px; }
.section .range { margin-left:0; }
.section ul { padding-left:22px; margin:14px 0 0; }
.section li { margin:7px 0; }
.section li::marker { color:var(--coral); }
table { width:100%; border-collapse:collapse; background:var(--card); border:1px solid var(--line); }
th, td { text-align:left; padding:11px 15px; border-bottom:1px solid var(--line); vertical-align:top; }
th { background:#efe8d8; font-size:13px; letter-spacing:.05em; }
tr:last-child td { border-bottom:0; }
td:first-child { width:24%; white-space:nowrap; color:var(--jade); }
.quiz { display:grid; gap:12px; counter-reset:q; }
details { background:var(--card); border:1px solid var(--line); border-radius:8px; padding:15px 19px; }
details summary { cursor:pointer; font-weight:700; list-style:none; display:flex; gap:12px; align-items:flex-start; }
details summary::-webkit-details-marker { display:none; }
.qnum { color:var(--coral); font-variant-numeric:tabular-nums; }
.answer { margin:12px 0 2px 29px; padding-top:12px; border-top:1px dashed var(--line); color:#364842; }
.note-list { padding-left:22px; margin:0; }
.note-list li { margin:8px 0; }
.uncertain { background:#fbf1e8; border-left:4px solid var(--coral); padding:15px 20px; border-radius:0 8px 8px 0; }
details.transcript { margin-top:12px; }
.tr-line { display:grid; grid-template-columns:58px 1fr; gap:13px; margin:10px 0; color:#3a4945; }
.tr-line .time { color:var(--muted); font-weight:500; }
footer { margin-top:64px; padding-top:18px; border-top:1px solid var(--line); color:var(--muted); font-size:12px; }
.print-btn { position:fixed; right:22px; bottom:22px; background:var(--ink); color:#fff; border:0;
             border-radius:999px; padding:11px 19px; font:inherit; cursor:pointer; box-shadow:0 5px 18px #0003; }
.empty { color:var(--muted); font-style:italic; }
@media (max-width:640px) { .page { padding:26px 18px 60px; } h1 { font-size:31px; } h2 { margin-top:38px; }
    .masthead { align-items:flex-start; flex-direction:column; } .mast-meta { text-align:left; }
    .section { padding:20px; } }
@media print {
    body { background:#fff; font-size:11pt; line-height:1.7; }
    .page { max-width:none; padding:0; }
    .print-btn { display:none !important; }
    .section, details, table { break-inside:avoid; }
    h2 { break-after:avoid; }
    a { color:inherit; text-decoration:none; }
    @page { size:A4; margin:16mm 15mm; }
}
"""


def render_export_html(snapshot: dict[str, Any]) -> str:
    """A self-contained, printable study document (no external assets)."""
    e = html.escape
    notes = snapshot.get("notes") or {}
    segments = snapshot.get("segments") or []
    title = snapshot.get("title") or "未命名课程"
    duration = _duration(snapshot)
    source_label = snapshot.get("source_label") or "电脑系统声音"
    sections = notes.get("sections") or []
    terms = notes.get("terms") or []
    questions = notes.get("questions") or []
    pitfalls = notes.get("pitfalls") or []
    uncertain = notes.get("uncertain") or []
    out: list[str] = []
    out.append("<!DOCTYPE html>")
    out.append('<html lang="zh-CN"><head><meta charset="utf-8">')
    out.append('<meta name="viewport" content="width=device-width,initial-scale=1">')
    out.append(f"<title>{e(title)} · 随堂记</title>")
    out.append(f"<style>{_EXPORT_CSS}</style></head><body>")
    out.append('<main class="page"><header class="masthead">')
    out.append('<div class="brand"><span class="brand-mark">▶</span> 随堂记 <span style="font-weight:400;color:var(--muted);font-size:12px;letter-spacing:.08em">LOCAL STUDY NOTES</span></div>')
    out.append(f'<div class="mast-meta">{e(_display_date(snapshot))}<br>{format_ts(duration)} · {e(source_label)}</div>')
    out.append("</header>")
    out.append(f"<h1>{e(title)}</h1>")
    out.append(
        f'<p class="subline">本机语音转写 {e(config.WHISPER_DISPLAY_NAME)}　·　本机整理 {e(config.MODEL_DISPLAY_NAME)}'
        + ("　·　实时草稿" if not notes.get("finalized") else "　·　已定稿")
        + "</p>"
    )
    if notes.get("summary"):
        out.append(f'<div class="summary"><span class="kicker">一句话概览</span>{e(notes["summary"])}</div>')
    else:
        out.append('<div class="summary"><span class="kicker">一句话概览</span>尚未整理出概览。</div>')

    if sections:
        out.append('<h2 id="map">知识地图</h2><nav class="map">')
        for i, sec in enumerate(sections, 1):
            out.append(
                f'<a href="#sec-{i}"><span class="time">{format_ts(sec.get("start"))} – {format_ts(sec.get("end"))}</span>'
                f'<span>{e(str(sec.get("heading") or ""))}</span></a>'
            )
        out.append("</nav>")
        out.append('<h2 id="notes">分节笔记</h2>')
        for i, sec in enumerate(sections, 1):
            out.append(f'<section class="section" id="sec-{i}">')
            out.append(f'<h3>{i}. {e(str(sec.get("heading") or ""))}</h3>')
            out.append(f'<span class="time range">{format_ts(sec.get("start"))} – {format_ts(sec.get("end"))}</span>')
            if sec.get("points"):
                out.append("<ul>")
                for p in sec["points"]:
                    out.append(f"<li>{e(str(p))}</li>")
                out.append("</ul>")
            out.append("</section>")

    if terms:
        out.append('<h2 id="terms">关键术语</h2><table><thead><tr><th>术语</th><th>解释</th></tr></thead><tbody>')
        for term in terms:
            out.append(
                f"<tr><td>{e(str(term.get('term') or ''))}</td>"
                f"<td>{e(str(term.get('definition') or ''))}</td></tr>"
            )
        out.append("</tbody></table>")

    if questions:
        out.append('<h2 id="quiz">自测题</h2><div class="quiz">')
        for i, item in enumerate(questions, 1):
            out.append('<details><summary><span class="qnum">%02d</span><span>%s</span></summary>' % (i, e(str(item.get("question") or ""))))
            out.append(f'<div class="answer"><strong>参考答案</strong><br>{e(str(item.get("answer") or ""))}</div></details>')
        out.append("</div>")

    if pitfalls:
        out.append('<h2 id="pitfalls">易错点</h2><ul class="note-list">')
        for p in pitfalls:
            out.append(f"<li>{e(str(p))}</li>")
        out.append("</ul>")
    if uncertain:
        out.append('<h2 id="uncertain">待核对</h2><div class="uncertain"><ul class="note-list">')
        for p in uncertain:
            out.append(f"<li>{e(str(p))}</li>")
        out.append("</ul></div>")

    if segments:
        out.append('<h2 id="transcript">完整逐字稿</h2>')
        out.append('<details class="transcript"><summary>展开逐字稿（%d 段）</summary><div>' % len(segments))
        for seg in segments:
            out.append(
                f'<p class="tr-line"><span class="time">{format_ts(seg.get("start"))}</span>'
                f'<span>{e(str(seg.get("text") or ""))}</span></p>'
            )
        out.append("</div></details>")

    out.append(
        "<footer>由随堂记在本机生成。逐字稿由语音识别产生，专有名词、数字和公式建议回看原视频核对。"
        "<br>在浏览器中点击右下角按钮，或按 Ctrl+P，即可打印或另存为 PDF。</footer>"
    )
    out.append('</main><button class="print-btn" onclick="window.print()">打印 / 存为 PDF</button></body></html>')
    return "\n".join(out)


def export_content(snapshot: dict[str, Any], fmt: str) -> tuple[str, str, str]:
    """Return (content, media_type, extension)."""
    if fmt in ("html", "htm"):
        return render_export_html(snapshot), "text/html; charset=utf-8", "html"
    return render_markdown(snapshot), "text/markdown; charset=utf-8", "md"

