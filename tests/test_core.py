from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from study import config
from study.exports import export_content, render_export_html, render_markdown
from study.llm import LLMError, extract_json_object
from study.notes import (
    align_section_timestamps,
    apply_final,
    empty_notes,
    fallback_finalize,
    format_ts,
    merge_live_delta,
)


def _delta(**overrides):
    value = {
        "summary": "学习率决定梯度下降的步长。",
        "heading": "核心直觉",
        "points": ["梯度给出上升最快的方向。", "参数沿负梯度方向更新。"],
        "terms": [{"term": "梯度", "definition": "函数上升最快的方向。"}],
        "question": "学习率太大会怎样？",
        "answer": "可能越过谷底并产生震荡。",
    }
    value.update(overrides)
    return value


class NotesTests(unittest.TestCase):
    def test_format_time(self):
        self.assertEqual(format_ts(0), "00:00")
        self.assertEqual(format_ts(65), "01:05")
        self.assertEqual(format_ts(3661), "1:01:01")

    def test_merge_live_delta_merges_same_heading_and_dedupes(self):
        first = merge_live_delta(empty_notes(), _delta(), 0, 12)
        second = merge_live_delta(
            first,
            _delta(
                points=["参数沿负梯度方向更新。", "学习率过大会造成震荡。"],
                terms=[{"term": "学习率", "definition": "每一步的步长。"}],
                question="",
                answer="",
            ),
            12,
            25,
        )
        self.assertEqual(len(second["sections"]), 1)
        section = second["sections"][0]
        self.assertEqual(section["heading"], "核心直觉")
        self.assertEqual(section["start"], 0)
        self.assertEqual(section["end"], 25)
        self.assertEqual(len(section["points"]), 3)
        self.assertEqual({t["term"] for t in second["terms"]}, {"梯度", "学习率"})
        self.assertEqual(len(second["questions"]), 1)
        self.assertEqual(second["updates"], 2)

    def test_merge_live_delta_creates_new_section(self):
        first = merge_live_delta(empty_notes(), _delta(), 0, 12)
        second = merge_live_delta(
            first,
            _delta(heading="局部最小值", points=["非凸函数可能停在局部最小值。"]),
            12,
            20,
        )
        self.assertEqual([s["heading"] for s in second["sections"]], ["核心直觉", "局部最小值"])
        self.assertEqual(second["sections"][-1]["start"], 12)

    def test_apply_final_accepts_clock_strings_and_sanitises_order(self):
        live = merge_live_delta(empty_notes(), _delta(), 0, 12)
        parsed = {
            "summary": "总结",
            "sections": [
                {"heading": "第二节", "start": "00:30", "end": "00:50", "points": ["b"]},
                {"heading": "第一节", "start": "00:05", "end": "00:30", "points": ["a"]},
            ],
            "terms": [{"term": "梯度", "definition": "方向"}],
            "quiz": [{"question": "q1", "answer": "a1"}],
            "pitfalls": ["易错点"],
            "uncertain": ["待核对"],
            "title": "新标题",
        }
        final, title = apply_final(live, parsed, 50)
        self.assertEqual(title, "新标题")
        self.assertTrue(final["finalized"])
        self.assertEqual([s["heading"] for s in final["sections"]], ["第一节", "第二节"])
        self.assertEqual(final["sections"][0]["start"], 5.0)
        self.assertEqual(final["sections"][0]["end"], 30.0)
        self.assertEqual(final["questions"][0]["question"], "q1")
        self.assertEqual(final["pitfalls"], ["易错点"])

    def test_fallback_builds_sections_without_llm(self):
        notes = empty_notes()
        segs = [
            {"start": 0, "end": 3, "text": "第一句话。第二句话！"},
            {"start": 3, "end": 6, "text": "第三句话？"},
        ]
        final = fallback_finalize(notes, segs, "模型不可用")
        self.assertTrue(final["sections"])
        self.assertTrue(final["summary"].startswith("第一句话"))
        self.assertTrue(any("模型不可用" in x for x in final["uncertain"]))

    def test_align_section_timestamps_uses_transcript_not_model_numbers(self):
        sections = [
            {"heading": "梯度下降原理与比喻", "points": ["站在山坡上，梯度指出上升最快的方向"]},
            {"heading": "参数更新规则与学习率", "points": ["新参数等于旧参数减去学习率乘以梯度"]},
            {"heading": "学习率调优与监控", "points": ["损失震荡就调小学习率，观察损失曲线"]},
            {"heading": "梯度下降的局限性", "points": ["非凸函数可能停在局部最小值或者平坦区域"]},
        ]
        segments = [
            {"start": 0, "end": 8, "text": "想象你站在山坡上，梯度指出上升最快的方向。"},
            {"start": 8, "end": 18, "text": "参数沿着负梯度方向更新，新参数等于旧参数减去学习率乘以梯度。"},
            {"start": 18, "end": 30, "text": "学习率过大会导致损失震荡。训练时要观察损失曲线，损失突然变大就调小学习率。"},
            {"start": 30, "end": 42, "text": "梯度下降在非凸函数上可能停在局部最小值或者平坦区域。"},
        ]
        aligned = align_section_timestamps(sections, segments)
        self.assertEqual(aligned, [(0.0, 8.0), (8.0, 18.0), (18.0, 30.0), (30.0, 42.0)])
        for previous, current in zip(aligned, aligned[1:]):
            self.assertLessEqual(previous[1], current[0])

    def test_align_section_timestamps_handles_single_section(self):
        aligned = align_section_timestamps(
            [{"heading": "全部内容", "points": ["任意"]}],
            [{"start": 1, "end": 4, "text": "a"}, {"start": 4, "end": 9, "text": "b"}],
        )
        self.assertEqual(aligned, [(1.0, 9.0)])


class ExportTests(unittest.TestCase):
    def _snapshot(self):
        n = merge_live_delta(empty_notes(), _delta(), 0, 12)
        return {
            "id": "test-session",
            "title": "梯度下降 <script>alert(1)</script>",
            "status": "done",
            "source_label": "系统声音 · 扬声器",
            "language": "zh",
            "created_ts": 1700000000,
            "audio_seconds": 12,
            "segments": [{"start": 0, "end": 5, "text": "这是逐字稿。"}],
            "notes": n,
        }

    def test_markdown_contains_core_sections(self):
        md = render_markdown(self._snapshot())
        self.assertIn("# 梯度下降", md)
        self.assertIn("## 分节笔记", md)
        self.assertIn("## 关键术语", md)
        self.assertIn("## 自测题", md)
        self.assertIn("## 完整逐字稿", md)

    def test_export_html_escapes_dynamic_text(self):
        html = render_export_html(self._snapshot())
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", html)
        self.assertNotIn("<script>alert(1)</script>", html)
        self.assertIn("<!DOCTYPE html>", html)
        self.assertIn("window.print()", html)

    def test_export_content_formats(self):
        snapshot = self._snapshot()
        md, mt, ext = export_content(snapshot, "md")
        self.assertIn("text/markdown", mt)
        self.assertEqual(ext, "md")
        html, mt2, ext2 = export_content(snapshot, "html")
        self.assertIn("text/html", mt2)
        self.assertEqual(ext2, "html")


class LlmParsingTests(unittest.TestCase):
    def test_plain_json(self):
        self.assertEqual(extract_json_object('{"a": 1}'), {"a": 1})

    def test_fenced_json_with_preface(self):
        self.assertEqual(extract_json_object('结果如下：\n```json\n{"a": "中文"}\n```'), {"a": "中文"})

    def test_invalid_raises(self):
        with self.assertRaises(LLMError):
            extract_json_object("不是 JSON")


class TemplateTests(unittest.TestCase):
    def test_index_has_exactly_one_token_placeholder(self):
        text = config.INDEX_TEMPLATE.read_text(encoding="utf-8")
        self.assertEqual(text.count("__APP_TOKEN__"), 1)
        self.assertIn('name="app-token"', text)


if __name__ == "__main__":
    unittest.main()
