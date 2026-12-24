from __future__ import annotations

import json
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.urls import reverse

from workbench.models import Evidence, Project, ResearchRun
from workbench.services.ai import AIJSONResult
from workbench.services.content_analysis import _extract_product_note_signal, build_content_profile
from workbench.services.reporting import synthesize_report
from workbench.services.sources import document_from_video_extraction
from workbench.services.video import VideoExtraction


def visual(*, medium: str = "2d_animation", ai_status: str = "uncertain") -> dict:
    return {
        "status": "completed",
        "summary": "二维动画人物与歌词字幕。",
        "medium": medium,
        "genre": "动画MV",
        "visual_style": "2D动画",
        "ai_generation": {
            "status": ai_status,
            "confidence": "low",
            "signals": ["仅凭成片无法确认"],
            "caveat": "缺作者说明",
        },
        "visible_content": ["人物", "字幕"],
        "production_signals": [],
        "likely_steps": ["剪辑"],
    }


def make_run(note: str, *, visual_analysis: dict | None = None) -> ResearchRun:
    owner = User.objects.create_user(username=f"note-{ResearchRun.objects.count()}", password="Test-pass-921!")
    project = Project.objects.create(
        owner=owner,
        title="补充说明测试",
        input_text="分析这个视频的制作流程",
        product_note=note,
        category=Project.Category.DIGITAL_CONTENT,
    )
    run = ResearchRun.objects.create(project=project, initiated_by=owner)
    extraction = VideoExtraction(
        title="实测视频",
        source_url="",
        publisher="用户上传",
        duration=42.9,
        method="ocr+vision" if visual_analysis else "ocr",
        ocr_rows=[{"time": 2, "texts": ["今晚要不要去看初雪"]}],
        visual_analysis=visual_analysis or {},
    )
    document = document_from_video_extraction(extraction, independence_key=f"upload:{run.pk}")
    Evidence.objects.create(run=run, **document.as_evidence_kwargs())
    return run


class ProductNoteFormTests(TestCase):
    def test_home_form_saves_optional_product_note_and_queues_run(self):
        user = User.objects.create_user(username="note-form", password="Test-pass-921!")
        self.client.force_login(user)
        page = self.client.get(reverse("workbench:home"))
        self.assertContains(page, "作品类型补充")
        response = self.client.post(
            reverse("workbench:home"),
            {
                "input_text": "https://www.bilibili.com/video/BV1rpUVzyENc",
                "product_note": "这是 2D AIGC 动画，主要用画面和歌词叙事",
                "category": "",
                "mode": "comprehensive",
                "depth": "standard",
            },
        )
        self.assertEqual(response.status_code, 302)
        project = Project.objects.get(owner=user)
        self.assertEqual(project.product_note, "这是 2D AIGC 动画，主要用画面和歌词叙事")
        self.assertEqual(project.category, Project.Category.DIGITAL_CONTENT)
        self.assertEqual(project.runs.get().status, ResearchRun.Status.QUEUED)


@override_settings(DEEPSEEK_API_KEY="")
class ProductNoteReasoningTests(TestCase):
    def test_user_note_can_support_2d_aigc_candidate_but_never_confirms_source(self):
        run = make_run("这是 2D AIGC 动画，作者说用 Seedance 做的", visual_analysis=visual())
        bundle = build_content_profile(run)
        profile = bundle["profile"]
        self.assertEqual(profile["key"], "2d_aigc")
        self.assertEqual(profile["ai_generation_status"], "likely")
        self.assertEqual(profile["user_note_status"], "used")
        self.assertIn("仅线索", " ".join(item["source"] for item in profile["evidence_basis"]))
        self.assertTrue(any("尚未由作者" in item for item in profile["limitations"]))
        video_tools = next(item for item in bundle["toolchain"] if item["role"] == "图生视频与抽卡")
        self.assertEqual(video_tools["certainty"], "候选工具链")

    def test_user_note_can_supply_missing_type_at_low_confidence(self):
        run = make_run("这是 2D AIGC 动画")
        profile = build_content_profile(run)["profile"]
        self.assertEqual(profile["key"], "2d_aigc")
        self.assertEqual(profile["confidence"], "low")
        self.assertEqual(profile["user_note_status"], "used")
        self.assertTrue(any("用户陈述" in item for item in profile["limitations"]))

    def test_irrelevant_user_note_is_ignored(self):
        run = make_run("我希望以后能商业化，最好成本低一点", visual_analysis=visual())
        profile = build_content_profile(run)["profile"]
        self.assertEqual(profile["user_note_status"], "ignored")
        self.assertFalse(any("用户补充说明" in item["source"] for item in profile["evidence_basis"]))
        self.assertTrue(any("已从品类判断中忽略" in item for item in profile["limitations"]))

    def test_conflicting_user_note_does_not_override_frame_evidence(self):
        run = make_run("这是 3D 建模动画", visual_analysis=visual())
        profile = build_content_profile(run)["profile"]
        self.assertIn(profile["key"], {"2d_animation", "2d_aigc"})
        self.assertTrue(any("不一致" in item and "画面证据为主" in item for item in profile["limitations"]))

    def test_negated_tool_type_is_not_counted_as_signal(self):
        signal = _extract_product_note_signal("这不是 3D，也不是 AI 生成，就是普通二维动画")
        self.assertEqual(signal["mediums"], ["2d_animation"])
        self.assertFalse(signal["ai"])

    @patch("workbench.services.reporting.chat_json")
    def test_report_prompt_ignores_irrelevant_user_note(self, mocked_chat):
        run = make_run("我主要想以后赚钱，预算越低越好", visual_analysis=visual())
        bundle = build_content_profile(run)
        mocked_chat.return_value = AIJSONResult(
            data={
                "claims": [],
                "strengths": [],
                "verdict": {"key": "validate_first", "headline": "先验证", "summary": "先做样片"},
                "minimum_path": {},
                "deep_analysis": {},
            },
            model="deepseek-flash",
            prompt_tokens=10,
            completion_tokens=10,
            latency_ms=10,
            estimated_cost=Decimal("0"),
        )
        synthesize_report(run, content_profile=bundle)
        prompt = mocked_chat.call_args.kwargs["user_prompt"]
        self.assertIn("已忽略", prompt)
        self.assertNotIn("预算越低越好", prompt)
