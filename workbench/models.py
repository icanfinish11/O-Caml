from __future__ import annotations

import secrets
import string
import uuid
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.contrib.auth.models import User
from django.db import models
from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver
from django.urls import reverse
from django.utils import timezone

from .storage import PrivateUploadStorage


private_upload_storage = PrivateUploadStorage()


class UserProfile(models.Model):
    class RiskTolerance(models.TextChoices):
        LOW = "low", "保守"
        MEDIUM = "medium", "适中"
        HIGH = "high", "愿意承担较高波动"

    class Experience(models.TextChoices):
        BEGINNER = "beginner", "初学"
        INTERMEDIATE = "intermediate", "有一些经验"
        ADVANCED = "advanced", "熟练"

    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="workbench_profile")
    display_name = models.CharField(max_length=80, blank=True)
    skills = models.TextField(blank=True, help_text="已经能做出来的能力，而不是正在看的课程。")
    budget_min = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    budget_max = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    weekly_hours = models.PositiveSmallIntegerField(null=True, blank=True)
    devices = models.CharField(max_length=240, blank=True)
    resources = models.TextField(blank=True)
    goals = models.TextField(blank=True)
    risk_tolerance = models.CharField(max_length=16, choices=RiskTolerance.choices, default=RiskTolerance.MEDIUM)
    experience_level = models.CharField(max_length=16, choices=Experience.choices, default=Experience.BEGINNER)
    completed_onboarding = models.BooleanField(default=False)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self) -> str:
        return self.display_name or self.user.get_username()


class InviteCode(models.Model):
    code = models.CharField(max_length=16, unique=True, editable=False)
    note = models.CharField(max_length=160, blank=True)
    created_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="created_invites")
    max_uses = models.PositiveSmallIntegerField(default=1)
    used_count = models.PositiveSmallIntegerField(default=0)
    expires_at = models.DateTimeField(null=True, blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def save(self, *args, **kwargs):
        if not self.code:
            alphabet = string.ascii_uppercase + string.digits
            while True:
                candidate = "".join(secrets.choice(alphabet) for _ in range(8))
                if not InviteCode.objects.filter(code=candidate).exists():
                    self.code = candidate
                    break
        super().save(*args, **kwargs)

    @property
    def is_valid(self) -> bool:
        if not self.is_active or self.used_count >= self.max_uses:
            return False
        return not (self.expires_at and self.expires_at <= timezone.now())

    def consume(self) -> None:
        if not self.is_valid:
            raise ValueError("Invite code is not valid.")
        self.used_count += 1
        if self.used_count >= self.max_uses:
            self.is_active = False
        self.save(update_fields=["used_count", "is_active"])

    def __str__(self) -> str:
        return f"{self.code} ({self.used_count}/{self.max_uses})"


class Project(models.Model):
    class Category(models.TextChoices):
        DIGITAL_CONTENT = "digital_content", "数字内容"
        SOFTWARE = "software", "软件与工具"
        AI_APPLICATION = "ai_application", "AI 应用"
        CREATOR_GOODS = "creator_goods", "数字设计转实体商品"
        GENERAL = "general", "通用项目"

    owner = models.ForeignKey(User, on_delete=models.CASCADE, related_name="projects")
    title = models.CharField(max_length=180)
    input_text = models.TextField()
    product_note = models.TextField(blank=True)
    input_urls = models.JSONField(default=list, blank=True)
    category = models.CharField(max_length=32, choices=Category.choices, default=Category.GENERAL)
    is_archived = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at"]
        indexes = [models.Index(fields=["owner", "-updated_at"])]

    def get_absolute_url(self) -> str:
        return reverse("workbench:project_detail", args=[self.pk])

    @property
    def latest_run(self):
        return self.runs.order_by("-created_at").first()


class ResearchRun(models.Model):
    class Status(models.TextChoices):
        QUEUED = "queued", "等待研究"
        RESEARCHING = "researching", "正在取证"
        VERIFYING = "verifying", "核验冲突"
        DRAFTING = "drafting", "形成判决"
        NEEDS_INPUT = "needs_input", "等待补充材料"
        COMPLETED = "completed", "已完成"
        FAILED = "failed", "失败"
        CANCELLED = "cancelled", "已取消"

    class Mode(models.TextChoices):
        COMPREHENSIVE = "comprehensive", "综合校准"
        EVIDENCE = "evidence", "实证与案例"
        REBUTTAL = "rebuttal", "反驳审查"
        TEARDOWN = "teardown", "作品拆解"

    class Depth(models.TextChoices):
        FAST = "fast", "快速初筛"
        STANDARD = "standard", "标准验证"
        DEEP = "deep", "深度补证"

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="runs")
    initiated_by = models.ForeignKey(User, on_delete=models.CASCADE, related_name="research_runs")
    mode = models.CharField(max_length=24, choices=Mode.choices, default=Mode.COMPREHENSIVE)
    depth = models.CharField(max_length=16, choices=Depth.choices, default=Depth.STANDARD)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.QUEUED)
    cancel_requested = models.BooleanField(default=False)
    progress = models.PositiveSmallIntegerField(default=0)
    current_stage = models.CharField(max_length=80, default="等待进入研究队列")
    evidence_goal = models.PositiveSmallIntegerField(default=4)
    estimated_cost = models.DecimalField(max_digits=8, decimal_places=4, default=Decimal("0"))
    actual_cost = models.DecimalField(max_digits=8, decimal_places=4, default=Decimal("0"))
    prompt_tokens = models.PositiveIntegerField(default=0)
    completion_tokens = models.PositiveIntegerField(default=0)
    model_used = models.CharField(max_length=80, blank=True)
    constraints_snapshot = models.JSONField(default=dict, blank=True)
    search_plan = models.JSONField(default=list, blank=True)
    search_stats = models.JSONField(default=dict, blank=True)
    blocking_issue = models.JSONField(default=dict, blank=True)
    error_message = models.TextField(blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["status", "created_at"]),
            models.Index(fields=["project", "-created_at"]),
        ]

    @property
    def is_terminal(self) -> bool:
        return self.status in {
            self.Status.COMPLETED,
            self.Status.NEEDS_INPUT,
            self.Status.FAILED,
            self.Status.CANCELLED,
        }

    @property
    def evidence_count(self) -> int:
        return self.evidence_items.count()

    @property
    def verified_evidence_count(self) -> int:
        return self.evidence_items.exclude(source_type="search_snippet").count()

    @property
    def lead_count(self) -> int:
        return self.evidence_items.filter(source_type="search_snippet").count()

    def get_absolute_url(self) -> str:
        return reverse("workbench:run_live", args=[self.pk])


class ResearchEvent(models.Model):
    class EventType(models.TextChoices):
        PLAN = "plan", "计划"
        SOURCE = "source", "来源"
        EVIDENCE = "evidence", "证据"
        CONFLICT = "conflict", "冲突"
        WARNING = "warning", "缺证"
        VERDICT = "verdict", "判决"
        SYSTEM = "system", "系统"

    run = models.ForeignKey(ResearchRun, on_delete=models.CASCADE, related_name="events")
    sequence = models.PositiveIntegerField(default=1)
    event_type = models.CharField(max_length=16, choices=EventType.choices, default=EventType.SYSTEM)
    title = models.CharField(max_length=160)
    detail = models.TextField(blank=True)
    payload = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["sequence", "created_at"]
        constraints = [models.UniqueConstraint(fields=["run", "sequence"], name="unique_run_event_sequence")]

    def save(self, *args, **kwargs):
        if not self.sequence:
            self.sequence = (self.run.events.order_by("-sequence").values_list("sequence", flat=True).first() or 0) + 1
        super().save(*args, **kwargs)


class Evidence(models.Model):
    class Tier(models.IntegerChoices):
        T1 = 1, "T1 · 硬证据"
        T2 = 2, "T2 · 一手实践"
        T3 = 3, "T3 · 二手材料"
        T4 = 4, "T4 · 弱证据"

    class Stance(models.TextChoices):
        SUPPORT = "support", "支持"
        OPPOSE = "oppose", "反对"
        NEUTRAL = "neutral", "中性"

    run = models.ForeignKey(ResearchRun, on_delete=models.CASCADE, related_name="evidence_items")
    title = models.CharField(max_length=240)
    url = models.URLField(max_length=700, blank=True)
    source_type = models.CharField(max_length=32)
    tier = models.PositiveSmallIntegerField(choices=Tier.choices, default=Tier.T3)
    stance = models.CharField(max_length=16, choices=Stance.choices, default=Stance.NEUTRAL)
    excerpt = models.TextField()
    locator = models.CharField(max_length=240, blank=True)
    publisher = models.CharField(max_length=160, blank=True)
    retrieved_at = models.DateTimeField(default=timezone.now)
    content_hash = models.CharField(max_length=64, blank=True)
    is_direct = models.BooleanField(default=False)
    independence_key = models.CharField(max_length=240)
    metadata = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["tier", "created_at"]


def private_evidence_visual_path(instance, filename: str) -> str:
    return f"evidence/{instance.evidence_id}/{uuid.uuid4().hex}.jpg"


class EvidenceVisual(models.Model):
    evidence = models.ForeignKey(Evidence, on_delete=models.CASCADE, related_name="visuals")
    image = models.FileField(upload_to=private_evidence_visual_path, storage=private_upload_storage)
    timestamp_seconds = models.FloatField(default=0)
    width = models.PositiveSmallIntegerField(default=0)
    height = models.PositiveSmallIntegerField(default=0)
    order = models.PositiveSmallIntegerField(default=0)
    content_hash = models.CharField(max_length=64, blank=True)
    caption = models.CharField(max_length=160, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["order", "timestamp_seconds", "id"]

    @property
    def time_label(self) -> str:
        seconds = max(0, int(self.timestamp_seconds or 0))
        return f"{seconds // 60:02d}:{seconds % 60:02d}"


@receiver(post_delete, sender=EvidenceVisual)
def delete_evidence_visual_file(sender, instance, **kwargs):
    if instance.image:
        instance.image.delete(save=False)


class Claim(models.Model):
    class Status(models.TextChoices):
        SUPPORTED = "supported", "有证据支持"
        CONTESTED = "contested", "存在冲突"
        UNKNOWN = "unknown", "尚未证实"

    class Confidence(models.TextChoices):
        HIGH = "high", "较高"
        MEDIUM = "medium", "中等"
        LOW = "low", "较低"

    run = models.ForeignKey(ResearchRun, on_delete=models.CASCADE, related_name="claims")
    text = models.CharField(max_length=400)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.UNKNOWN)
    confidence = models.CharField(max_length=16, choices=Confidence.choices, default=Confidence.LOW)
    rationale = models.TextField(blank=True)
    supporting_evidence = models.ManyToManyField(Evidence, blank=True, related_name="supporting_claims")
    opposing_evidence = models.ManyToManyField(Evidence, blank=True, related_name="opposing_claims")
    order = models.PositiveSmallIntegerField(default=1)

    class Meta:
        ordering = ["order", "id"]


class EvidenceConflict(models.Model):
    run = models.ForeignKey(ResearchRun, on_delete=models.CASCADE, related_name="conflicts")
    summary = models.TextField()
    resolution = models.TextField()
    evidence_ids = models.JSONField(default=list, blank=True)
    severity = models.CharField(max_length=16, default="medium")


class Verdict(models.Model):
    class Key(models.TextChoices):
        NOT_RECOMMENDED = "not_recommended", "暂不建议"
        INSUFFICIENT = "insufficient", "证据不足"
        VALIDATE_FIRST = "validate_first", "先做最小验证"
        CONDITIONAL_GO = "conditional_go", "满足条件下可做"

    run = models.OneToOneField(ResearchRun, on_delete=models.CASCADE, related_name="verdict")
    key = models.CharField(max_length=24, choices=Key.choices)
    headline = models.CharField(max_length=180)
    summary = models.TextField()
    conditions = models.JSONField(default=list, blank=True)
    confidence_note = models.CharField(max_length=240, blank=True)
    coverage_note = models.CharField(max_length=240, blank=True)
    strengths = models.JSONField(default=list, blank=True)
    counterarguments = models.JSONField(default=list, blank=True)
    failure_modes = models.JSONField(default=list, blank=True)
    deep_analysis = models.JSONField(default=dict, blank=True)
    is_fragile = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    @property
    def tone(self) -> str:
        return {
            self.Key.CONDITIONAL_GO: "positive",
            self.Key.VALIDATE_FIRST: "caution",
            self.Key.INSUFFICIENT: "unknown",
            self.Key.NOT_RECOMMENDED: "negative",
        }.get(self.key, "neutral")


class MinimumPath(models.Model):
    run = models.OneToOneField(ResearchRun, on_delete=models.CASCADE, related_name="minimum_path")
    deliverable = models.CharField(max_length=300)
    cost_low = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0"))
    cost_high = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0"))
    currency = models.CharField(max_length=8, default="CNY")
    duration_days_low = models.PositiveSmallIntegerField(default=1)
    duration_days_high = models.PositiveSmallIntegerField(default=3)
    steps = models.JSONField(default=list)
    stop_conditions = models.JSONField(default=list)
    questions = models.JSONField(default=list)
    if_then = models.JSONField(default=list)


def private_upload_path(instance, filename: str) -> str:
    suffix = "." + filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    return f"{instance.project_id}/{uuid.uuid4().hex}{suffix}"


class ProjectUpload(models.Model):
    class Kind(models.TextChoices):
        VIDEO = "video", "视频文件"
        AUDIO = "audio", "音频文件"
        TRANSCRIPT = "transcript", "字幕或文字稿"

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="uploads")
    uploaded_by = models.ForeignKey(User, on_delete=models.CASCADE, related_name="uploads")
    kind = models.CharField(max_length=16, choices=Kind.choices)
    file = models.FileField(upload_to=private_upload_path, storage=private_upload_storage)
    original_name = models.CharField(max_length=255)
    content_type = models.CharField(max_length=120, blank=True)
    size = models.PositiveBigIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    processed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]


class PracticeRecord(models.Model):
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="practices")
    run = models.ForeignKey(ResearchRun, on_delete=models.SET_NULL, null=True, related_name="practices")
    owner = models.ForeignKey(User, on_delete=models.CASCADE, related_name="practices")
    actual_cost = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    actual_days = models.PositiveSmallIntegerField(null=True, blank=True)
    deliverable_url = models.URLField(max_length=700, blank=True)
    outcome_summary = models.TextField()
    feedback = models.TextField(blank=True)
    followed_stop_condition = models.BooleanField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]


class Debrief(models.Model):
    class Decision(models.TextChoices):
        CONTINUE = "continue", "继续投入"
        STOP = "stop", "停止"
        PIVOT = "pivot", "缩小或转向"

    practice = models.OneToOneField(PracticeRecord, on_delete=models.CASCADE, related_name="debrief")
    what_expected = models.TextField()
    what_happened = models.TextField()
    why = models.TextField()
    decision = models.CharField(max_length=16, choices=Decision.choices)
    summary = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)


class ShareLink(models.Model):
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="share_links")
    run = models.ForeignKey(ResearchRun, on_delete=models.CASCADE, related_name="share_links")
    token = models.CharField(max_length=48, unique=True, editable=False)
    created_by = models.ForeignKey(User, on_delete=models.CASCADE, related_name="share_links")
    expires_at = models.DateTimeField(null=True, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)
    snapshot = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def save(self, *args, **kwargs):
        if not self.token:
            self.token = secrets.token_urlsafe(24)
        super().save(*args, **kwargs)

    @property
    def is_valid(self) -> bool:
        if self.revoked_at:
            return False
        return not (self.expires_at and self.expires_at <= timezone.now())


class ApiUsage(models.Model):
    provider = models.CharField(max_length=40)
    model = models.CharField(max_length=80)
    operation = models.CharField(max_length=80)
    run = models.ForeignKey(ResearchRun, on_delete=models.SET_NULL, null=True, blank=True, related_name="api_usages")
    prompt_tokens = models.PositiveIntegerField(default=0)
    completion_tokens = models.PositiveIntegerField(default=0)
    cached_tokens = models.PositiveIntegerField(default=0)
    estimated_cost = models.DecimalField(max_digits=8, decimal_places=4, default=Decimal("0"))
    latency_ms = models.PositiveIntegerField(default=0)
    success = models.BooleanField(default=True)
    error_type = models.CharField(max_length=80, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]


class PromptVersion(models.Model):
    key = models.CharField(max_length=64)
    name = models.CharField(max_length=120)
    content = models.TextField()
    version = models.PositiveIntegerField(default=1)
    is_active = models.BooleanField(default=False)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["key", "-version"]
        constraints = [models.UniqueConstraint(fields=["key", "version"], name="unique_prompt_version")]


class DataSourceConfig(models.Model):
    key = models.CharField(max_length=64, unique=True)
    name = models.CharField(max_length=120)
    enabled = models.BooleanField(default=True)
    config = models.JSONField(default=dict, blank=True)
    status = models.CharField(max_length=40, default="ready")
    last_checked_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)


class VerifiedDossier(models.Model):
    canonical_url = models.CharField(max_length=700, unique=True)
    title = models.CharField(max_length=240)
    evidence = models.JSONField(default=list)
    report_data = models.JSONField(default=dict, blank=True)
    verified_at = models.DateTimeField(default=timezone.now)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at"]

    def __str__(self) -> str:
        return self.title


class AuditLog(models.Model):
    actor = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="audit_logs")
    action = models.CharField(max_length=80)
    target_type = models.CharField(max_length=80)
    target_id = models.CharField(max_length=80)
    detail = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]


@receiver(post_save, sender=User)
def ensure_user_profile(sender, instance, created, **kwargs):
    if created:
        UserProfile.objects.create(user=instance)
