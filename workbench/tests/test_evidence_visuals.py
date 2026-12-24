from __future__ import annotations

import base64
from datetime import timedelta

from django.contrib.auth.models import User
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from workbench.models import Evidence, EvidenceVisual, MinimumPath, Project, ResearchRun, ShareLink, Verdict
from workbench.services.debrief import freeze_report_snapshot
from workbench.services.evidence_visuals import save_visual_frames
from workbench.services.sources import document_from_video_extraction
from workbench.services.video import VideoExtraction, _select_persistable_frames


def frame_data_url(suffix: int = 0) -> str:
    content = b"\xff\xd8\xff" + bytes([suffix % 256]) + b"\xff\xd9"
    return "data:image/jpeg;base64," + base64.b64encode(content).decode("ascii")


def make_run(owner: User) -> ResearchRun:
    project = Project.objects.create(
        owner=owner,
        title="证据图文测试",
        input_text="分析这个视频",
        category=Project.Category.DIGITAL_CONTENT,
    )
    return ResearchRun.objects.create(project=project, initiated_by=owner, status=ResearchRun.Status.COMPLETED, progress=100)


class EvidenceVisualPersistenceTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username="visual-owner", password="Test-pass-921!")
        self.run = make_run(self.owner)
        self.evidence = Evidence.objects.create(
            run=self.run,
            title="上传视频正文",
            source_type="video_content",
            tier=2,
            publisher="用户上传",
            excerpt="画面与文字证据。",
            locator="video-content",
            independence_key="video:visual-test",
            is_direct=True,
        )

    def test_visual_frames_are_limited_persisted_and_removed_with_evidence(self):
        frames = [
            {"time": index * 3.0, "width": 480, "height": 270, "data_url": frame_data_url(index)}
            for index in range(6)
        ]
        saved = save_visual_frames(self.evidence, frames)
        self.assertEqual(saved, 4)
        visuals = list(self.evidence.visuals.all())
        self.assertEqual(len(visuals), 4)
        self.assertEqual([item.order for item in visuals], [0, 1, 2, 3])
        self.assertEqual(visuals[0].time_label, "00:00")
        self.assertEqual(visuals[1].time_label, "00:03")
        self.assertTrue(all(item.content_hash for item in visuals))
        names = [item.image.name for item in visuals]
        self.assertTrue(all(name for name in names))
        self.evidence.delete()
        self.assertFalse(EvidenceVisual.objects.filter(evidence_id=self.evidence.pk).exists())

    def test_selected_frames_are_spread_across_existing_samples(self):
        samples = [{"time": index, "data_url": frame_data_url(index)} for index in range(6)]
        selected = _select_persistable_frames({"frame_samples": samples})
        self.assertEqual(len(selected), 4)
        self.assertEqual([item["time"] for item in selected], [0, 2, 3, 5])

    def test_source_document_carries_frames_without_dumping_them_into_evidence_metadata(self):
        frames = [{"time": 1.0, "width": 480, "height": 270, "data_url": frame_data_url(1)}]
        extraction = VideoExtraction(
            title="测试视频",
            source_url="",
            publisher="用户上传",
            duration=10,
            method="ocr+vision",
            visual_frames=frames,
        )
        document = document_from_video_extraction(extraction, independence_key="video:frames")
        self.assertEqual(len(document.visual_frames), 1)
        self.assertNotIn("visual_frames", document.as_evidence_kwargs())


class EvidenceVisualAccessTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username="access-owner", password="Test-pass-921!")
        self.other = User.objects.create_user(username="access-other", password="Test-pass-921!")
        self.run = make_run(self.owner)
        self.evidence = Evidence.objects.create(
            run=self.run,
            title="有视频帧的证据",
            url="https://example.com/video",
            source_type="video_content",
            tier=2,
            publisher="example.com",
            excerpt="用于验证图片与文字对照。",
            locator="video-content",
            independence_key="video:access",
            is_direct=True,
        )
        save_visual_frames(
            self.evidence,
            [{"time": 2.0, "width": 480, "height": 270, "data_url": frame_data_url(2)}],
        )
        self.visual = self.evidence.visuals.get()

    def test_authenticated_owner_can_read_private_visual_with_etag(self):
        self.client.force_login(self.owner)
        url = reverse("workbench:evidence_visual", args=[self.visual.pk])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "image/jpeg")
        self.assertIn("private", response["Cache-Control"])
        etag = response["ETag"]
        b"".join(response.streaming_content)
        cached = self.client.get(url, HTTP_IF_NONE_MATCH=etag)
        self.assertEqual(cached.status_code, 304)

        self.client.force_login(self.other)
        self.assertEqual(self.client.get(url).status_code, 404)

    def test_share_token_can_read_only_images_from_its_run(self):
        share = ShareLink.objects.create(
            project=self.run.project,
            run=self.run,
            created_by=self.owner,
            expires_at=timezone.now() + timedelta(days=1),
            snapshot=freeze_report_snapshot(self.run),
        )
        url = reverse("workbench:share_visual", args=[share.token, self.visual.pk])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        b"".join(response.streaming_content)

        share.revoked_at = timezone.now()
        share.save(update_fields=["revoked_at"])
        self.assertEqual(self.client.get(url).status_code, 404)

    def test_report_prefetches_visuals_and_renders_lazy_images_and_link_fallback(self):
        Verdict.objects.create(
            run=self.run,
            key=Verdict.Key.VALIDATE_FIRST,
            headline="先验证",
            summary="先做样片",
        )
        MinimumPath.objects.create(
            run=self.run,
            deliverable="样片",
            cost_low=0,
            cost_high=100,
            duration_days_low=1,
            duration_days_high=3,
        )
        Evidence.objects.create(
            run=self.run,
            title="只有链接的证据",
            url="https://github.com/example/project",
            source_type="article",
            tier=3,
            publisher="GitHub",
            excerpt="文字证据。",
            locator="body-text",
            independence_key="web:fallback",
        )
        self.client.force_login(self.owner)
        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(reverse("workbench:project_detail", args=[self.run.project_id]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'loading="lazy"')
        self.assertContains(response, reverse("workbench:evidence_visual", args=[self.visual.pk]))
        self.assertContains(response, "SOURCE LINK")
        visual_queries = [query for query in queries.captured_queries if "workbench_evidencevisual" in query["sql"].lower()]
        self.assertEqual(len(visual_queries), 1)

    def test_share_snapshot_contains_visual_metadata_and_renders_token_image_url(self):
        Verdict.objects.create(
            run=self.run,
            key=Verdict.Key.VALIDATE_FIRST,
            headline="先验证",
            summary="先做样片",
        )
        MinimumPath.objects.create(
            run=self.run,
            deliverable="样片",
            cost_low=0,
            cost_high=100,
            duration_days_low=1,
            duration_days_high=3,
        )
        snapshot = freeze_report_snapshot(self.run)
        share = ShareLink.objects.create(
            project=self.run.project,
            run=self.run,
            created_by=self.owner,
            snapshot=snapshot,
        )
        self.assertEqual(snapshot["evidence"][0]["visuals"][0]["id"], self.visual.pk)
        response = self.client.get(reverse("workbench:share_view", args=[share.token]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, reverse("workbench:share_visual", args=[share.token, self.visual.pk]))
