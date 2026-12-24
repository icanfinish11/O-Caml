from __future__ import annotations

from decimal import Decimal
from unittest.mock import Mock, patch

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings

from workbench.models import Evidence, Project, ProjectUpload, ResearchRun
from workbench.services.ai import AIJSONResult, AIResponseError, chat_json
from workbench.services.content_analysis import build_content_profile
from workbench.services.research import process_run
from workbench.services.search import SearchDiscovery
from workbench.services.sources import document_from_video_extraction
from workbench.services.video import VideoExtraction, _analyze_visual_frames


def make_run(owner: User) -> ResearchRun:
    project = Project.objects.create(
        owner=owner,
        title="最新二维动画样片",
        input_text="分析这支视频的制作流程",
        category=Project.Category.DIGITAL_CONTENT,
    )
    return ResearchRun.objects.create(project=project, initiated_by=owner)


def visual_analysis(*, status: str = "uncertain") -> dict:
    return {
        "status": "completed",
        "summary": "二维动画人物与雪景、教室场景，末段进入黑底大字排版。",
        "medium": "mixed",
        "genre": "剧情向音乐短片/MV",
        "visual_style": "日系2D动画，暖冷色对比，叠加歌词字幕和排版字卡。",
        "ai_generation": {
            "status": status,
            "confidence": "low",
            "signals": ["成片帧无法直接证明制作工具"],
            "caveat": "缺少作者制作说明。",
        },
        "visible_content": ["教室里的老师", "雪夜街景里的女学生", "黑底大字45"],
        "production_signals": [
            {"signal": "人物和字幕分层", "interpretation": "后期字幕与画面分离", "confidence": "medium"}
        ],
        "likely_steps": ["关键帧设计", "视频片段生成", "剪辑与字幕包装"],
        "sample_times": [0.0, 10.0, 26.0, 42.0],
        "model": "deepseek-flash",
    }


class MultimodalRequestTests(TestCase):
    @override_settings(DEEPSEEK_API_KEY="test-key")
    def test_image_requests_send_content_blocks_without_json_mode(self):
        response = Mock(status_code=200)
        response.json.return_value = {
            "choices": [{"finish_reason": "stop", "message": {"content": '{"ok":true}'}}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 20},
        }
        with patch("workbench.services.ai.requests.post", return_value=response) as post:
            result = chat_json(
                system_prompt="只返回 JSON",
                user_prompt="判断画面",
                operation="test_vision",
                image_data_urls=["data:image/jpeg;base64,AAAA"],
            )
        payload = post.call_args.kwargs["json"]
        self.assertNotIn("response_format", payload)
        self.assertIsInstance(payload["messages"][1]["content"], list)
        self.assertEqual(payload["messages"][1]["content"][1]["type"], "image_url")
        self.assertTrue(result.data["ok"])

    @override_settings(DEEPSEEK_API_KEY="test-key")
    @patch("workbench.services.ai.chat_json")
    def test_2d_ai_unlikely_is_normalized_to_uncertain(self, mocked_chat):
        mocked_chat.return_value = AIJSONResult(
            data={
                "summary": "二维动画人物与排版字卡。",
                "medium": "mixed",
                "genre": "MV",
                "visual_style": "2D动画",
                "ai_generation": {
                    "status": "unlikely",
                    "confidence": "medium",
                    "signals": ["线条稳定"],
                    "caveat": "仅凭帧无法确认。",
                },
                "visible_content": ["人物"],
                "production_signals": [],
                "likely_steps": ["剪辑"],
            },
            model="deepseek-flash",
            prompt_tokens=100,
            completion_tokens=20,
            latency_ms=10,
            estimated_cost=Decimal("0"),
        )
        analysis, _ = _analyze_visual_frames(
            {"frame_samples": [{"time": 1.0, "data_url": "data:image/jpeg;base64,AAAA"}]},
            title="样片",
            publisher="用户上传",
            duration=40,
        )
        self.assertEqual(analysis["ai_generation"]["status"], "uncertain")
        self.assertIn("无法排除 AI", analysis["ai_generation"]["caveat"])

    @override_settings(DEEPSEEK_API_KEY="test-key")
    @patch("workbench.services.ai.chat_json")
    def test_visual_length_failure_retries_with_three_representative_frames(self, mocked_chat):
        success = AIJSONResult(
            data={
                "summary": "二维动画人物、歌词字幕和字卡。",
                "medium": "2d_animation",
                "genre": "MV",
                "visual_style": "2D动画",
                "ai_generation": {
                    "status": "uncertain",
                    "confidence": "low",
                    "signals": ["仅凭成片无法确认"],
                    "caveat": "缺作者说明",
                },
                "visible_content": ["人物"],
                "production_signals": [],
                "likely_steps": ["剪辑"],
            },
            model="deepseek-flash",
            prompt_tokens=100,
            completion_tokens=20,
            latency_ms=10,
            estimated_cost=Decimal("0"),
        )
        mocked_chat.side_effect = [AIResponseError("模型输出达到长度上限。"), success]
        frames = [
            {"time": float(index), "data_url": f"data:image/jpeg;base64,AAAA{index}"}
            for index in range(6)
        ]
        analysis, _ = _analyze_visual_frames(
            {"frame_samples": frames},
            title="样片",
            publisher="用户上传",
            duration=40,
        )
        self.assertEqual(analysis["status"], "completed")
        self.assertEqual(mocked_chat.call_count, 2)
        self.assertEqual(len(mocked_chat.call_args_list[1].kwargs["image_data_urls"]), 3)
        self.assertEqual(mocked_chat.call_args_list[0].kwargs["max_tokens"], 7500)
        self.assertEqual(mocked_chat.call_args_list[1].kwargs["max_tokens"], 7000)


@override_settings(DEEPSEEK_API_KEY="")
class ContentProfileAndPipelineTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="profile-user", password="Test-pass-921!")

    def test_2d_candidate_combines_frame_profile_with_candidate_ai_route(self):
        run = make_run(self.user)
        extraction = VideoExtraction(
            title="实测二维动画",
            source_url="",
            publisher="用户上传",
            duration=42.9,
            method="ocr+vision",
            ocr_rows=[{"time": 2, "texts": ["今晚要不要去看初雪"]}],
            visual_analysis=visual_analysis(),
        )
        document = document_from_video_extraction(extraction, independence_key="upload:video")
        Evidence.objects.create(run=run, **document.as_evidence_kwargs())
        bundle = build_content_profile(run)
        profile = bundle["profile"]
        self.assertEqual(profile["key"], "2d_animation")
        self.assertIn("2D AIGC", profile["label"])
        self.assertEqual(profile["route_family"], "2d_aigc")
        self.assertEqual(profile["ai_generation_status"], "uncertain")
        self.assertTrue(any("抽样帧" in item["source"] for item in profile["evidence_basis"]))
        stages = [step["stage"] for step in bundle["production_route"]]
        self.assertTrue(any("导演" in stage for stage in stages))
        self.assertTrue(any("关键帧" in stage for stage in stages))
        self.assertTrue(any("抽卡" in stage for stage in stages))
        self.assertIn("Seedance", bundle["production_route"][3]["stack"])
        self.assertTrue(any("候选路线" in item for item in profile["limitations"]))

    def test_hex_url_parameter_does_not_trigger_3d_classification(self):
        run = make_run(self.user)
        run.project.input_text = "https://www.bilibili.com/video/BV1rpUVzyENc?vd_source=e0bf687488b88a823d0874722e45de74"
        run.project.input_urls = [run.project.input_text]
        run.project.save(update_fields=["input_text", "input_urls"])
        extraction = VideoExtraction(
            title="实测视频",
            source_url="",
            publisher="用户上传",
            duration=42.9,
            method="ocr",
            ocr_rows=[{"time": 2, "texts": ["今晚要不要去看初雪"]}],
        )
        document = document_from_video_extraction(extraction, independence_key="upload:no-vision")
        Evidence.objects.create(run=run, **document.as_evidence_kwargs())
        profile = build_content_profile(run)["profile"]
        self.assertNotEqual(profile["key"], "3d_animation")
        self.assertNotIn("3D", profile["label"])

    @patch("workbench.services.reporting.chat_json")
    @patch("workbench.services.research.discover_search_candidates")
    @patch("workbench.services.research.extract_video_content_local")
    def test_uploaded_video_persists_profile_and_route_even_when_gate_blocks(
        self, extract_local, discover, report_chat
    ):
        run = make_run(self.user)
        material = ProjectUpload.objects.create(
            project=run.project,
            uploaded_by=self.user,
            kind=ProjectUpload.Kind.VIDEO,
            file=SimpleUploadedFile("latest.mp4", b"fake-video", content_type="video/mp4"),
            original_name="latest.mp4",
            content_type="video/mp4",
            size=10,
        )
        run.constraints_snapshot = {"upload_id": material.pk}
        run.save(update_fields=["constraints_snapshot"])
        extract_local.return_value = VideoExtraction(
            title="latest.mp4",
            source_url="",
            publisher="用户上传",
            duration=42.9,
            method="ocr+vision",
            ocr_rows=[{"time": 2, "texts": ["今晚要不要去看初雪"]}],
            visual_analysis=visual_analysis(),
            ocr_attempted=True,
        )
        discover.return_value = SearchDiscovery([], [], {"providers": {}, "raw_candidates": 0, "selected_candidates": 0})
        report_chat.return_value = AIJSONResult(
            data={
                "claims": [],
                "strengths": [],
                "verdict": {"key": "validate_first", "headline": "先验证", "summary": "先做样片"},
                "minimum_path": {"deliverable": "15 秒样片"},
                "deep_analysis": {"capability_stack": []},
            },
            model="deepseek-flash",
            prompt_tokens=10,
            completion_tokens=10,
            latency_ms=10,
            estimated_cost=Decimal("0"),
        )
        try:
            result = process_run(run.pk)
            result.refresh_from_db()
            self.assertEqual(result.status, ResearchRun.Status.COMPLETED)
            deep = result.verdict.deep_analysis
            self.assertEqual(deep["content_profile"]["key"], "2d_animation")
            self.assertGreaterEqual(len(deep["production_route"]), 5)
            prompt = report_chat.call_args.kwargs["user_prompt"]
            self.assertIn("<content_profile>", prompt)
            self.assertIn("2D AIGC", prompt)
            self.assertIn("不得取消或弱化这条复现路线", prompt)
        finally:
            material.file.delete(save=False)
