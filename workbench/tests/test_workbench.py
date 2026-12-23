from __future__ import annotations

from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from workbench.models import (
    Claim,
    Debrief,
    Evidence,
    MinimumPath,
    PracticeRecord,
    Project,
    ProjectUpload,
    ResearchRun,
    ShareLink,
    VerifiedDossier,
    Verdict,
)
from workbench.services.ai import AIJSONResult, AIServiceUnavailable
from workbench.services.query_planning import plan_ai_search_queries
from workbench.services.reporting import evaluate_evidence_gate, persist_report, synthesize_report
from workbench.services.research import process_run
from workbench.services.search import (
    SearchCandidate,
    SearchDiscovery,
    _matches_topic,
    _relevance_terms,
    _github_keywords,
    build_search_queries,
    clean_topic,
)
from workbench.services.sources import SourceDocument, SourceError, assert_public_url, extract_urls
from workbench.services.sources import document_from_video_extraction
from workbench.services.video import (
    VideoContentUnavailable,
    VideoExtraction,
    _with_retry,
    is_video_url,
)


def make_user(username: str = "owner", staff: bool = False) -> User:
    return User.objects.create_user(username=username, password="Test-pass-921!", is_staff=staff)


def make_run(owner: User, urls: list[str] | None = None, depth: str = "standard") -> ResearchRun:
    project = Project.objects.create(
        owner=owner,
        title="测试项目",
        input_text="我想验证一个具体想法",
        input_urls=urls or [],
        category=Project.Category.SOFTWARE,
    )
    return ResearchRun.objects.create(project=project, initiated_by=owner, depth=depth)


def add_evidence(run: ResearchRun, *, tier: int, key: str, title: str) -> Evidence:
    return Evidence.objects.create(
        run=run,
        title=title,
        url=f"https://example.com/{key}",
        source_type="github" if tier == 1 else "article",
        tier=tier,
        publisher=key,
        excerpt=f"关于 {title} 的可核验摘录。",
        locator="paragraph-1",
        independence_key=key,
        is_direct=tier == 1,
    )


class InviteAndAuthTests(TestCase):
    def setUp(self):
        self.admin = make_user("admin", staff=True)
        response = self.client.post(
            reverse("workbench:login"),
            {"username": "admin", "password": "Test-pass-921!"},
        )
        self.assertEqual(response.status_code, 302)
        self.client.post(reverse("workbench:ops"), {"note": "test", "max_uses": 1, "valid_days": 7})
        self.client.post(reverse("workbench:logout"))

    def test_register_requires_and_consumes_valid_invite(self):
        from workbench.models import InviteCode

        invite = InviteCode.objects.get()
        bad = self.client.post(
            reverse("workbench:register"),
            {
                "invite_code": "WRONG123",
                "username": "creator",
                "display_name": "创作者",
                "password1": "Strong-pass-921!",
                "password2": "Strong-pass-921!",
            },
        )
        self.assertEqual(bad.status_code, 200)
        self.assertFalse(User.objects.filter(username="creator").exists())

        good = self.client.post(
            reverse("workbench:register"),
            {
                "invite_code": invite.code,
                "username": "creator",
                "display_name": "创作者",
                "password1": "Strong-pass-921!",
                "password2": "Strong-pass-921!",
            },
        )
        self.assertEqual(good.status_code, 302)
        invite.refresh_from_db()
        self.assertEqual(invite.used_count, 1)
        self.assertFalse(invite.is_active)
        self.assertEqual(User.objects.get(username="creator").workbench_profile.display_name, "创作者")


class EvidenceAndReportTests(TestCase):
    def setUp(self):
        self.user = make_user()

    def test_extract_urls_deduplicates_and_trims_punctuation(self):
        urls = extract_urls("看这个 https://github.com/a/b。还有 https://github.com/a/b，最后 https://example.com/x?q=1")
        self.assertEqual(urls, ["https://github.com/a/b", "https://example.com/x?q=1"])

    def test_private_and_local_urls_are_rejected(self):
        for url in ["http://127.0.0.1:8000/healthz", "http://10.0.0.5/admin", "http://169.254.169.254/latest/meta-data", "file:///etc/passwd"]:
            with self.assertRaises(SourceError):
                assert_public_url(url)

    def test_gate_requires_two_independent_groups_and_hard_evidence(self):
        run = make_run(self.user)
        add_evidence(run, tier=3, key="site-a", title="文章一")
        add_evidence(run, tier=3, key="site-b", title="文章二")
        self.assertFalse(evaluate_evidence_gate(run).passed)
        add_evidence(run, tier=1, key="github:repo", title="仓库")
        self.assertTrue(evaluate_evidence_gate(run).passed)

    def test_search_snippets_are_leads_and_do_not_count_toward_gate(self):
        run = make_run(self.user)
        add_evidence(run, tier=1, key="github:repo", title="仓库")
        Evidence.objects.create(
            run=run,
            title="线索",
            url="https://example.com/lead",
            source_type="search_snippet",
            tier=4,
            publisher="example.com",
            excerpt="搜索摘要",
            locator="ddgs",
            independence_key="lead:one",
        )
        gate = evaluate_evidence_gate(run)
        self.assertFalse(gate.passed)
        self.assertEqual(gate.total, 1)
        self.assertEqual(gate.lead_count, 1)

    def test_query_plan_covers_practice_failure_and_official_sources(self):
        queries = build_search_queries(
            "做一个 AI 视频工具",
            Project.Category.AI_APPLICATION,
            "standard",
            ["示例作品"],
            ["AI video generation failure limitations"],
        )
        joined = " ".join(queries)
        self.assertIn("失败", joined)
        self.assertIn("官方文档", joined)
        self.assertTrue(any("示例作品" in query for query in queries))
        self.assertIn("AI video generation failure limitations", queries)

    def test_topic_cleaning_uses_the_first_meaningful_clause(self):
        topic = clean_topic("我想做一个面向独立开发者的 AI 竞品分析工具，帮助收集公开案例并定位风险")
        self.assertEqual(topic, "面向独立开发者的 AI 竞品分析工具")

    def test_github_issue_relevance_rejects_generic_ai_match(self):
        terms = _relevance_terms("AI 竞品分析工具")
        self.assertTrue(_matches_topic("竞品分析工具在真实项目里的限制", terms))
        self.assertFalse(_matches_topic("AI 开源趋势日报", terms))

    def test_github_query_keeps_only_core_english_keywords(self):
        self.assertEqual(
            _github_keywords("AI competitor analysis tool indie developers public case studies tech stack"),
            "competitor analysis",
        )

    @patch("workbench.services.search._ddgs_search", return_value=[])
    @patch("workbench.services.search._bing_rss_search")
    def test_bing_rss_takes_over_when_ddgs_is_rate_limited(self, bing, ddgs):
        from workbench.services.search import discover_search_candidates

        bing.return_value = [
            SearchCandidate(
                "https://example.com/case",
                "真实实践案例",
                "失败与成本复盘",
                "bing_rss",
                "test",
                0,
            )
        ]
        result = discover_search_candidates("制作原创动画短片", Project.Category.DIGITAL_CONTENT, "fast")
        self.assertEqual(result.stats["providers"].get("ddgs"), 0)
        self.assertGreaterEqual(result.stats["providers"].get("bing_rss"), 1)
        self.assertEqual(result.candidates[0].provider, "bing_rss")

    @patch("workbench.services.reporting.chat_json")
    def test_ai_report_is_persisted_with_evidence_links(self, chat_json):
        run = make_run(self.user)
        first = add_evidence(run, tier=1, key="github:repo", title="真实仓库")
        second = add_evidence(run, tier=3, key="article:demo", title="实践文章")
        chat_json.return_value = AIJSONResult(
            data={
                "title": "测试",
                "claims": [
                    {
                        "text": "存在可复用的开源实现",
                        "status": "supported",
                        "confidence": "high",
                        "rationale": "仓库提供直接证据。",
                        "supporting_evidence_ids": ["E1"],
                        "opposing_evidence_ids": [],
                    }
                ],
                "strengths": ["已有开源基础"],
                "counterarguments": [{"argument": "维护成本可能被低估", "response": "需检查 issue 与发布频率", "evidence_ids": ["E1"]}],
                "conflicts": [],
                "verdict": {
                    "key": "validate_first",
                    "headline": "先做最小验证，不要直接重投",
                    "summary": "开源实现存在，但投入前仍应先验证成本。",
                    "conditions": ["先完成一个可展示的最小实验"],
                    "confidence_note": "有源码证据，仍缺一手结果。",
                    "is_fragile": False,
                },
                "minimum_path": {
                    "deliverable": "一个最小可运行样件",
                    "cost_low": 0,
                    "cost_high": 50,
                    "currency": "CNY",
                    "duration_days_low": 1,
                    "duration_days_high": 3,
                    "steps": [{"title": "跑通", "action": "复现仓库最小示例", "output": "运行截图"}],
                    "stop_conditions": ["两天内无法运行"],
                    "questions": ["复现失败是否来自许可证限制？"],
                    "if_then": [{"if": "两天内无法运行", "then": "停止继续买工具"}],
                },
                "failure_modes": ["只看了 README，没有实际运行"],
            },
            model="deepseek-flash",
            prompt_tokens=100,
            completion_tokens=80,
            latency_ms=500,
        )
        data = synthesize_report(run)
        run.refresh_from_db()
        self.assertEqual(run.prompt_tokens, 100)
        self.assertEqual(run.completion_tokens, 80)
        self.assertEqual(run.model_used, "deepseek-flash")
        verdict = persist_report(run, data)
        self.assertEqual(verdict.key, Verdict.Key.VALIDATE_FIRST)
        claim = Claim.objects.get(run=run)
        self.assertEqual(list(claim.supporting_evidence.all()), [first])
        self.assertEqual(list(claim.opposing_evidence.all()), [])
        self.assertEqual(run.minimum_path.steps[0]["title"], "跑通")
        self.assertNotEqual(second.pk, first.pk)

    @patch("workbench.services.reporting.chat_json", side_effect=AIServiceUnavailable("offline"))
    def test_insufficient_evidence_cannot_be_overridden(self, chat_json):
        run = make_run(self.user)
        add_evidence(run, tier=3, key="site-a", title="单一文章")
        data = synthesize_report(run)
        verdict = persist_report(run, data)
        self.assertEqual(verdict.key, Verdict.Key.INSUFFICIENT)
        self.assertTrue(verdict.is_fragile)
        self.assertTrue(run.minimum_path.stop_conditions)

    @patch("workbench.services.reporting.chat_json", side_effect=AssertionError("must not be called"))
    def test_zero_evidence_uses_rules_without_llm_call(self, chat_json):
        run = make_run(self.user)
        data = synthesize_report(run)
        chat_json.assert_not_called()
        self.assertEqual(data["verdict"]["key"], "insufficient")
        run.refresh_from_db()
        self.assertEqual(run.model_used, "规则引擎")


@override_settings(DEEPSEEK_API_KEY="", RESEARCH_MAX_SOURCES=8)
class VideoPolicyTests(TestCase):
    def setUp(self):
        self.user = make_user()

    def test_video_urls_and_media_extensions_are_detected(self):
        self.assertTrue(is_video_url("https://www.bilibili.com/video/BV14RULzhERj"))
        self.assertTrue(is_video_url("https://youtu.be/abc123"))
        self.assertTrue(is_video_url("https://cdn.example.com/demo.mp4"))
        self.assertFalse(is_video_url("https://github.com/example/repo"))

    @override_settings(VIDEO_DOWNLOAD_MAX_ATTEMPTS=3, VIDEO_RETRY_BACKOFF_SECONDS=0)
    def test_retry_only_transient_video_failures_with_backoff_log(self):
        calls = {"count": 0}

        def operation():
            calls["count"] += 1
            if calls["count"] == 1:
                raise VideoContentUnavailable("RATE_LIMITED", "平台限流")
            if calls["count"] == 2:
                raise VideoContentUnavailable("TIMEOUT", "超时")
            return "ok"

        attempts = []
        self.assertEqual(_with_retry("下载", attempts, operation), "ok")
        self.assertEqual(calls["count"], 3)
        self.assertTrue(any("RATE_LIMITED" in item and "重试" in item for item in attempts))

    @override_settings(VIDEO_DOWNLOAD_MAX_ATTEMPTS=3, VIDEO_RETRY_BACKOFF_SECONDS=0)
    def test_non_retryable_video_failure_stops_after_first_attempt(self):
        calls = {"count": 0}

        def operation():
            calls["count"] += 1
            raise VideoContentUnavailable("LOGIN_REQUIRED", "需要登录")

        with self.assertRaises(VideoContentUnavailable):
            _with_retry("下载", [], operation)
        self.assertEqual(calls["count"], 1)

    @patch("workbench.services.reporting.chat_json")
    @patch("workbench.services.research.discover_search_candidates")
    @patch("workbench.services.sources.ingest_url")
    def test_unreadable_user_video_stops_search_and_llm(self, ingest_url, discover, chat_json):
        run = make_run(self.user, urls=["https://www.bilibili.com/video/BV14RULzhERj"])
        ingest_url.side_effect = VideoContentUnavailable(
            "LOGIN_REQUIRED",
            "该视频需要登录或 Cookie 才能读取。",
            attempts=["yt-dlp 元数据探测失败：LOGIN_REQUIRED"],
        )
        result = process_run(run.pk)
        result.refresh_from_db()
        self.assertEqual(result.status, ResearchRun.Status.NEEDS_INPUT)
        self.assertEqual(result.blocking_issue["code"], "LOGIN_REQUIRED")
        discover.assert_not_called()
        chat_json.assert_not_called()
        self.assertEqual(result.evidence_items.count(), 0)

    @patch("workbench.services.reporting.chat_json", side_effect=AIServiceUnavailable("offline"))
    @patch("workbench.services.research.discover_search_candidates")
    @patch("workbench.services.sources.ingest_url")
    def test_readable_video_content_enters_evidence_pool(self, ingest_url, discover, chat_json):
        extraction = VideoExtraction(
            title="真实视频",
            source_url="https://www.bilibili.com/video/BV14RULzhERj",
            publisher="UP主",
            duration=120,
            method="asr",
            language="ja",
            language_probability=0.99,
            transcript_segments=[{"start": 0, "end": 90, "text": "これは動画の内容を説明する十分な長さの文字起こしです。" * 3}],
            transcript_chars=120,
            transcript_coverage=90,
        )
        document = document_from_video_extraction(extraction)
        ingest_url.return_value = document
        discover.return_value = SearchDiscovery([], [], {"providers": {}, "raw_candidates": 0, "selected_candidates": 0})
        run = make_run(self.user, urls=["https://www.bilibili.com/video/BV14RULzhERj"])
        result = process_run(run.pk)
        result.refresh_from_db()
        self.assertEqual(result.status, ResearchRun.Status.COMPLETED)
        evidence = result.evidence_items.get()
        self.assertEqual(evidence.source_type, "video_content")
        self.assertEqual(evidence.tier, 2)
        self.assertTrue(evidence.metadata["content_ready"])

    @patch("workbench.services.reporting.chat_json", side_effect=AIServiceUnavailable("offline"))
    @patch("workbench.services.research.discover_search_candidates")
    def test_uploaded_transcript_bypasses_platform_video_download(self, discover, chat_json):
        run = make_run(self.user, urls=[])
        transcript_text = "这是用户上传的视频文字稿，用来验证系统不会继续依赖平台下载，并且会基于真实内容继续研究。" * 2
        material = ProjectUpload.objects.create(
            project=run.project,
            uploaded_by=self.user,
            kind=ProjectUpload.Kind.TRANSCRIPT,
            file=SimpleUploadedFile("transcript.txt", transcript_text.encode("utf-8"), content_type="text/plain"),
            original_name="transcript.txt",
            content_type="text/plain",
            size=len(transcript_text.encode("utf-8")),
        )
        run.constraints_snapshot = {"upload_id": material.pk}
        run.save(update_fields=["constraints_snapshot"])
        discover.return_value = SearchDiscovery([], [], {"providers": {}, "raw_candidates": 0, "selected_candidates": 0})
        try:
            result = process_run(run.pk)
            result.refresh_from_db()
            material.refresh_from_db()
            self.assertEqual(result.status, ResearchRun.Status.COMPLETED)
            evidence = result.evidence_items.get()
            self.assertEqual(evidence.source_type, "video_content")
            self.assertEqual(evidence.metadata["method"], "uploaded_transcript")
            self.assertIsNotNone(material.processed_at)
        finally:
            material.file.delete(save=False)

    def test_upload_view_queues_new_run_after_blocked_video(self):
        run = make_run(self.user, urls=["https://www.bilibili.com/video/BV14RULzhERj"])
        run.status = ResearchRun.Status.NEEDS_INPUT
        run.blocking_issue = {"code": "RATE_LIMITED", "message": "平台限流", "attempts": []}
        run.save(update_fields=["status", "blocking_issue"])
        self.client.force_login(self.user)
        upload = SimpleUploadedFile("clip.txt", ("这是一个足够长的上传文字稿内容，用于验证上传入口和重新排队流程。" * 3).encode("utf-8"), content_type="text/plain")
        response = self.client.post(reverse("workbench:project_upload", args=[run.project.pk]), {"file": upload})
        self.assertEqual(response.status_code, 302)
        material = ProjectUpload.objects.get()
        rerun = run.project.runs.order_by("-created_at").first()
        self.assertEqual(rerun.status, ResearchRun.Status.QUEUED)
        self.assertEqual(rerun.constraints_snapshot["upload_id"], material.pk)
        material.file.delete(save=False)


class QueryPlanningTests(TestCase):
    def setUp(self):
        self.user = make_user()

    @patch("workbench.services.query_planning.chat_json")
    def test_ai_query_plan_is_short_deduplicated_and_accounted(self, chat_json):
        run = make_run(self.user)
        chat_json.return_value = AIJSONResult(
            data={"queries": ["AI animation failure cost", "AI animation failure cost", "official animation docs", "github open source animation"]},
            model="deepseek-flash",
            prompt_tokens=80,
            completion_tokens=30,
            latency_ms=200,
            estimated_cost=Decimal("0.001"),
        )
        queries = plan_ai_search_queries(
            input_text="制作原创动画短片",
            category=Project.Category.DIGITAL_CONTENT,
            depth="fast",
            seed_titles=[],
            run=run,
        )
        self.assertEqual(queries, ["AI animation failure cost", "official animation docs"])
        run.refresh_from_db()
        self.assertEqual(run.prompt_tokens, 80)
        self.assertEqual(run.completion_tokens, 30)
        self.assertEqual(run.actual_cost, Decimal("0.001"))


@override_settings(DEEPSEEK_API_KEY="")
class PipelineTests(TestCase):
    def setUp(self):
        self.user = make_user()

    @patch("workbench.services.reporting.chat_json", side_effect=AIServiceUnavailable("offline"))
    @patch("workbench.services.research.discover_search_candidates")
    @patch("workbench.services.sources.ingest_url")
    def test_worker_processes_sources_and_falls_back_honestly(self, ingest_url, discover, chat_json):
        discover.return_value = SearchDiscovery([], [], {"providers": {}, "raw_candidates": 0, "selected_candidates": 0})
        run = make_run(self.user, urls=["https://github.com/example/demo", "https://example.com/article"])
        ingest_url.side_effect = [
            SourceDocument(
                title="example/demo",
                url="https://github.com/example/demo",
                source_type="github",
                publisher="GitHub",
                tier=1,
                excerpt="README 与仓库数据。",
                locator="repository=example/demo",
                independence_key="github:example/demo",
                is_direct=True,
                metadata={"stars": 10},
            ),
            SourceDocument(
                title="实践文章",
                url="https://example.com/article",
                source_type="article",
                publisher="example.com",
                tier=3,
                excerpt="作者复盘。",
                locator="body-text",
                independence_key="web:example.com",
                is_direct=False,
                metadata={},
            ),
        ]
        result = process_run(run.pk)
        result.refresh_from_db()
        self.assertEqual(result.status, ResearchRun.Status.COMPLETED)
        self.assertEqual(result.progress, 100)
        self.assertEqual(result.evidence_items.count(), 2)
        self.assertEqual(result.events.filter(event_type="evidence").count(), 2)
        self.assertEqual(result.verdict.key, Verdict.Key.INSUFFICIENT)
        self.assertTrue(result.verdict.summary)

    @patch("workbench.services.reporting.chat_json", side_effect=AIServiceUnavailable("offline"))
    @patch("workbench.services.research.discover_search_candidates")
    @patch("workbench.services.sources.ingest_url")
    def test_software_idea_without_links_uses_discovered_sources(self, ingest_url, discover, chat_json):
        run = make_run(self.user, urls=[])
        discover.return_value = SearchDiscovery(
            ["tool 开源 GitHub", "tool 失败 复盘"],
            [
                SearchCandidate("https://github.com/a/one", "a/one", "repo one", "github_repo", "tool 开源 GitHub", 0),
                SearchCandidate("https://github.com/b/two", "b/two", "repo two", "github_repo", "tool 开源 GitHub", 1),
            ],
            {"providers": {"github_repo": 2}, "raw_candidates": 2, "selected_candidates": 2},
        )
        ingest_url.side_effect = [
            SourceDocument("a/one", "https://github.com/a/one", "github", "GitHub", 1, "repo one", "r1", "github:a/one", True, {}),
            SourceDocument("b/two", "https://github.com/b/two", "github", "GitHub", 1, "repo two", "r2", "github:b/two", True, {}),
        ]
        result = process_run(run.pk)
        result.refresh_from_db()
        self.assertEqual(result.status, ResearchRun.Status.COMPLETED)
        self.assertEqual(result.evidence_items.count(), 2)
        self.assertEqual(len(result.search_plan), 2)
        self.assertEqual(result.search_stats["supplement_added"], 2)
        self.assertTrue(result.events.filter(title__contains="发现 2 个补充候选").exists())

    @patch("workbench.services.reporting.chat_json", side_effect=AIServiceUnavailable("offline"))
    @patch("workbench.services.research.discover_search_candidates")
    @patch("workbench.services.sources.ingest_url")
    def test_failed_supplement_becomes_unverified_lead_only(self, ingest_url, discover, chat_json):
        run = make_run(self.user, urls=["https://example.com/direct"])
        discover.return_value = SearchDiscovery(
            ["topic 失败 复盘"],
            [SearchCandidate("https://example.com/blocked", "被拦截页面", "看起来相关的摘要", "ddgs", "topic 失败 复盘", 0)],
            {"providers": {"ddgs": 1}, "raw_candidates": 1, "selected_candidates": 1},
        )
        ingest_url.side_effect = [
            SourceDocument("直接来源", "https://example.com/direct", "article", "example.com", 3, "正文", "body", "web:example.com", False, {}),
            SourceError("403 Forbidden"),
        ]
        result = process_run(run.pk)
        result.refresh_from_db()
        lead = result.evidence_items.get(source_type="search_snippet")
        self.assertEqual(lead.tier, 4)
        self.assertTrue(lead.metadata["needs_verification"])
        self.assertEqual(result.verdict.key, Verdict.Key.INSUFFICIENT)
        self.assertEqual(result.search_stats["leads_added"], 1)

    @patch("workbench.services.reporting.chat_json")
    @patch("workbench.services.research.discover_search_candidates")
    def test_verified_dossier_short_circuits_network_search_and_llm(self, discover, chat_json):
        VerifiedDossier.objects.create(
            canonical_url="https://bilibili.com/video/BV14RULzhERj",
            title="金标准档案",
            evidence=[
                {
                    "title": "视频审计证据",
                    "url": "https://www.bilibili.com/video/BV14RULzhERj",
                    "source_type": "reference_dossier",
                    "publisher": "公开视频审计",
                    "tier": 2,
                    "stance": "neutral",
                    "excerpt": "已审计的完整视频内容。",
                    "locator": "video-audit",
                    "independence_key": "reference:test",
                    "is_direct": True,
                    "metadata": {"reference": True},
                }
            ],
            report_data={
                "claims": [
                    {
                        "text": "这是 AI 原生动画短片",
                        "status": "supported",
                        "confidence": "high",
                        "rationale": "作者评论和视频内容一致。",
                        "supporting_evidence_ids": ["E1"],
                        "opposing_evidence_ids": [],
                    }
                ],
                "strengths": ["制作路线已核实"],
                "counterarguments": [],
                "conflicts": [],
                "verdict": {
                    "key": "validate_first",
                    "headline": "先用样片验证",
                    "summary": "先做 30 秒样片。",
                    "conditions": ["完成 5 个镜头"],
                    "confidence_note": "有视频与作者证据",
                    "is_fragile": False,
                },
                "minimum_path": {
                    "deliverable": "30 秒样片",
                    "cost_low": 0,
                    "cost_high": 500,
                    "duration_days_low": 3,
                    "duration_days_high": 7,
                    "steps": [{"title": "做样片", "action": "完成 5 个镜头", "output": "样片"}],
                    "stop_conditions": ["无法保持角色一致"],
                    "questions": ["是否需要配音？"],
                    "if_then": [{"if": "镜头不可用", "then": "缩到单镜头"}],
                },
                "failure_modes": ["直接做整片"],
                "deep_analysis": {
                    "capability_stack": [{"layer": "导演", "capability": "分镜", "stack": "分镜表", "acceptance": "5 个镜头"}],
                    "learning_order": [{"title": "样片", "detail": "先做 30 秒"}],
                    "wrong_paths": [{"title": "先学三渲二", "reason": "不是主路线"}],
                    "cost_and_risk": "先小额验证",
                    "auxiliary_role": "辅助证据不能替代视频拆解",
                },
            },
        )
        run = make_run(self.user, urls=["https://www.bilibili.com/video/BV14RULzhERj?vd_source=test"])
        result = process_run(run.pk)
        result.refresh_from_db()
        self.assertEqual(result.status, ResearchRun.Status.COMPLETED)
        self.assertEqual(result.model_used, "verified_reference")
        self.assertEqual(result.prompt_tokens, 0)
        self.assertEqual(result.verdict.deep_analysis["capability_stack"][0]["layer"], "导演")
        discover.assert_not_called()
        chat_json.assert_not_called()


class AccessAndSharingTests(TestCase):
    def setUp(self):
        self.owner = make_user("owner")
        self.other = make_user("other")
        self.client.force_login(self.owner)

    def _completed_run(self):
        run = make_run(self.owner)
        run.status = ResearchRun.Status.COMPLETED
        run.progress = 100
        run.search_plan = ["测试查询 失败 复盘"]
        run.search_stats = {"supplement_added": 1, "leads_added": 1}
        run.finished_at = timezone.now()
        run.save(update_fields=["status", "progress", "finished_at", "search_plan", "search_stats"])
        Evidence.objects.create(
            run=run,
            title="线索：未能打开的页面",
            url="https://example.com/lead",
            source_type="search_snippet",
            tier=4,
            publisher="example.com",
            excerpt="搜索摘要，未核实。",
            locator="ddgs rank=1",
            independence_key="lead:test",
            metadata={"needs_verification": True},
        )
        Verdict.objects.create(
            run=run,
            key=Verdict.Key.VALIDATE_FIRST,
            headline="先做最小验证",
            summary="这是一份可核验的测试判决。",
            conditions=["先完成三天样件"],
            confidence_note="证据有限但可行动",
            coverage_note="2 条独立证据",
            strengths=["有开源基础"],
        )
        MinimumPath.objects.create(
            run=run,
            deliverable="最小样件",
            cost_low=Decimal("0"),
            cost_high=Decimal("100"),
            duration_days_low=1,
            duration_days_high=3,
            steps=[{"title": "做样件", "action": "动手", "output": "样件"}],
            stop_conditions=["超过预算两倍"],
            questions=["是否有人愿意使用？"],
            if_then=[{"if": "做不出来", "then": "停止加预算"}],
        )
        return run

    def test_owner_can_share_snapshot_without_private_profile(self):
        self.owner.workbench_profile.skills = "TOP-SECRET-SKILL"
        self.owner.workbench_profile.budget_max = Decimal("9988")
        self.owner.workbench_profile.save()
        run = self._completed_run()
        response = self.client.post(reverse("workbench:project_share_create", args=[run.project.pk]), {"expiry_days": "7"})
        self.assertEqual(response.status_code, 302)
        share = ShareLink.objects.get()
        self.client.logout()
        public = self.client.get(reverse("workbench:share_view", args=[share.token]))
        self.assertEqual(public.status_code, 200)
        self.assertContains(public, "先做最小验证")
        self.assertNotContains(public, "TOP-SECRET-SKILL")
        self.assertNotContains(public, "9988")

    def test_revoked_share_returns_404(self):
        run = self._completed_run()
        self.client.post(reverse("workbench:project_share_create", args=[run.project.pk]), {"expiry_days": "7"})
        share = ShareLink.objects.get()
        self.client.post(reverse("workbench:share_revoke", args=[share.pk]))
        self.client.logout()
        response = self.client.get(reverse("workbench:share_view", args=[share.token]))
        self.assertEqual(response.status_code, 404)

    def test_other_user_cannot_read_project(self):
        run = self._completed_run()
        self.client.force_login(self.other)
        response = self.client.get(reverse("workbench:project_detail", args=[run.project.pk]))
        self.assertEqual(response.status_code, 404)

    @patch("workbench.services.debrief.chat_json", side_effect=AIServiceUnavailable("offline"))
    def test_practice_creates_debrief(self, chat_json):
        run = self._completed_run()
        response = self.client.post(
            reverse("workbench:practice_create", args=[run.pk]),
            {
                "actual_cost": "80",
                "actual_days": "4",
                "deliverable_url": "https://example.com/demo",
                "outcome_summary": "完成了一个可运行样件。",
                "feedback": "两位目标用户愿意继续试用。",
                "followed_stop_condition": "",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(PracticeRecord.objects.count(), 1)
        self.assertEqual(Debrief.objects.count(), 1)


class HealthTests(TestCase):
    def test_healthz_reports_database(self):
        response = self.client.get(reverse("workbench:healthz"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "ok")


class PageSmokeTests(TestCase):
    def setUp(self):
        self.owner = make_user("pages", staff=True)
        self.owner.workbench_profile.display_name = "页面测试员"
        self.owner.workbench_profile.skills = "Python"
        self.owner.workbench_profile.save()

    def test_public_auth_pages_render(self):
        for name in ["workbench:login", "workbench:register"]:
            response = self.client.get(reverse(name))
            self.assertEqual(response.status_code, 200)
            self.assertContains(response, "O-Caml")

    def test_authenticated_pages_render(self):
        self.client.force_login(self.owner)
        for name in ["workbench:home", "workbench:profile", "workbench:practice_index", "workbench:evidence_index", "workbench:ops"]:
            response = self.client.get(reverse(name))
            self.assertEqual(response.status_code, 200, msg=f"{name} returned {response.status_code}")

    def test_run_and_report_pages_render(self):
        self.client.force_login(self.owner)
        run = make_run(self.owner)
        live = self.client.get(reverse("workbench:run_live", args=[run.pk]))
        self.assertEqual(live.status_code, 200)
        self.assertContains(live, "研究记录")

        run.status = ResearchRun.Status.COMPLETED
        run.progress = 100
        run.search_plan = ["测试查询 失败 复盘"]
        run.search_stats = {"supplement_added": 1, "leads_added": 1}
        run.finished_at = timezone.now()
        run.save(update_fields=["status", "progress", "finished_at", "search_plan", "search_stats"])
        Evidence.objects.create(
            run=run,
            title="线索：未能打开的页面",
            url="https://example.com/lead",
            source_type="search_snippet",
            tier=4,
            publisher="example.com",
            excerpt="搜索摘要，未核实。",
            locator="ddgs rank=1",
            independence_key="lead:page-test",
            metadata={"needs_verification": True},
        )
        Verdict.objects.create(
            run=run,
            key=Verdict.Key.INSUFFICIENT,
            headline="证据不足，暂不能判决",
            summary="还需要两类独立证据。",
            conditions=["先补充来源"],
            confidence_note="证据覆盖不足",
            coverage_note="0 条证据",
            strengths=["问题已经足够具体"],
            deep_analysis={
                "capability_stack": [{"layer": "能力", "capability": "拆镜", "stack": "分镜表", "acceptance": "可验收"}],
                "learning_order": [{"title": "先样片", "detail": "先做 30 秒"}],
                "wrong_paths": [{"title": "先学三渲二", "reason": "与目标不符"}],
                "cost_and_risk": "先验证",
                "auxiliary_role": "只作辅助",
            },
            is_fragile=True,
        )
        MinimumPath.objects.create(
            run=run,
            deliverable="一个样件",
            cost_low=0,
            cost_high=50,
            duration_days_low=1,
            duration_days_high=3,
            steps=[{"title": "做样件", "action": "动手", "output": "样件"}],
            stop_conditions=["预算超限"],
            questions=["是否有人需要？"],
            if_then=[{"if": "失败", "then": "停止"}],
        )
        report = self.client.get(reverse("workbench:project_detail", args=[run.project.pk]))
        self.assertEqual(report.status_code, 200)
        self.assertContains(report, "证据不足，暂不能判决")
        self.assertContains(report, "检索查询")
        self.assertContains(report, "未核实线索")
        self.assertContains(report, "能力与技术栈")
        self.assertContains(report, "先学三渲二")

    def test_blocked_video_page_renders_upload_form(self):
        self.client.force_login(self.owner)
        run = make_run(self.owner, urls=["https://www.bilibili.com/video/BV14RULzhERj"])
        run.status = ResearchRun.Status.NEEDS_INPUT
        run.finished_at = timezone.now()
        run.blocking_issue = {
            "code": "NO_READABLE_CONTENT",
            "message": "未提取到足够的对白字幕、语音转写或画面文字。",
            "attempts": ["音频转写：0 字", "关键帧 OCR：0 字"],
        }
        run.save(update_fields=["status", "finished_at", "blocking_issue"])
        response = self.client.get(reverse("workbench:project_detail", args=[run.project.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "分析已停止")
        self.assertContains(response, "上传并重新提取")
