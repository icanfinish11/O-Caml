from __future__ import annotations

from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from workbench.models import (
    Claim,
    Debrief,
    Evidence,
    MinimumPath,
    PracticeRecord,
    Project,
    ResearchRun,
    ShareLink,
    Verdict,
)
from workbench.services.ai import AIJSONResult, AIServiceUnavailable
from workbench.services.reporting import evaluate_evidence_gate, persist_report, synthesize_report
from workbench.services.research import process_run
from workbench.services.sources import SourceDocument, SourceError, assert_public_url, extract_urls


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


class PipelineTests(TestCase):
    def setUp(self):
        self.user = make_user()

    @patch("workbench.services.reporting.chat_json", side_effect=AIServiceUnavailable("offline"))
    @patch("workbench.services.sources.ingest_url")
    def test_worker_processes_sources_and_falls_back_honestly(self, ingest_url, chat_json):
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
    @patch("workbench.services.sources.ingest_url")
    @patch("workbench.services.research.discover_project_urls")
    def test_software_idea_without_links_uses_github_discovery(self, discover, ingest_url, chat_json):
        run = make_run(self.user, urls=[])
        discover.return_value = (["https://github.com/a/one", "https://github.com/b/two"], "")
        ingest_url.side_effect = [
            SourceDocument("a/one", "https://github.com/a/one", "github", "GitHub", 1, "repo one", "r1", "github:a/one", True, {}),
            SourceDocument("b/two", "https://github.com/b/two", "github", "GitHub", 1, "repo two", "r2", "github:b/two", True, {}),
        ]
        result = process_run(run.pk)
        result.refresh_from_db()
        self.assertEqual(result.status, ResearchRun.Status.COMPLETED)
        self.assertEqual(result.evidence_items.count(), 2)
        self.assertTrue(result.events.filter(title__contains="自动发现 2 个").exists())


class AccessAndSharingTests(TestCase):
    def setUp(self):
        self.owner = make_user("owner")
        self.other = make_user("other")
        self.client.force_login(self.owner)

    def _completed_run(self):
        run = make_run(self.owner)
        run.status = ResearchRun.Status.COMPLETED
        run.progress = 100
        run.finished_at = timezone.now()
        run.save(update_fields=["status", "progress", "finished_at"])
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
        run.finished_at = timezone.now()
        run.save(update_fields=["status", "progress", "finished_at"])
        Verdict.objects.create(
            run=run,
            key=Verdict.Key.INSUFFICIENT,
            headline="证据不足，暂不能判决",
            summary="还需要两类独立证据。",
            conditions=["先补充来源"],
            confidence_note="证据覆盖不足",
            coverage_note="0 条证据",
            strengths=["问题已经足够具体"],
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
