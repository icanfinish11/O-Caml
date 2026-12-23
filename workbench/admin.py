from django.contrib import admin

from .models import (
    ApiUsage,
    AuditLog,
    Claim,
    DataSourceConfig,
    Debrief,
    Evidence,
    EvidenceConflict,
    InviteCode,
    MinimumPath,
    PracticeRecord,
    Project,
    ProjectUpload,
    PromptVersion,
    ResearchEvent,
    ResearchRun,
    ShareLink,
    UserProfile,
    VerifiedDossier,
    Verdict,
)


admin.site.site_header = "O-Caml 运营台"
admin.site.site_title = "O-Caml Ops"
admin.site.index_title = "证据、任务与系统配置"


@admin.register(UserProfile)
class UserProfileAdmin(admin.ModelAdmin):
    list_display = ("user", "display_name", "experience_level", "risk_tolerance", "updated_at")
    search_fields = ("user__username", "display_name", "skills", "goals")


@admin.register(InviteCode)
class InviteCodeAdmin(admin.ModelAdmin):
    list_display = ("code", "note", "used_count", "max_uses", "is_active", "expires_at", "created_at")
    list_filter = ("is_active",)
    search_fields = ("code", "note")
    readonly_fields = ("code", "used_count", "created_at")


@admin.register(Project)
class ProjectAdmin(admin.ModelAdmin):
    list_display = ("title", "owner", "category", "is_archived", "created_at", "updated_at")
    list_filter = ("category", "is_archived")
    search_fields = ("title", "input_text", "owner__username")
    readonly_fields = ("created_at", "updated_at")


@admin.register(ProjectUpload)
class ProjectUploadAdmin(admin.ModelAdmin):
    list_display = ("original_name", "project", "uploaded_by", "kind", "size", "processed_at", "created_at")
    list_filter = ("kind",)
    search_fields = ("original_name", "project__title", "uploaded_by__username")
    readonly_fields = ("size", "content_type", "created_at", "processed_at")


@admin.register(ResearchRun)
class ResearchRunAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "project",
        "initiated_by",
        "mode",
        "depth",
        "status",
        "progress",
        "prompt_tokens",
        "completion_tokens",
        "created_at",
    )
    list_filter = ("status", "mode", "depth", "model_used")
    search_fields = ("project__title", "initiated_by__username", "model_used")
    readonly_fields = (
        "started_at",
        "finished_at",
        "created_at",
        "prompt_tokens",
        "completion_tokens",
        "actual_cost",
    )


@admin.register(ResearchEvent)
class ResearchEventAdmin(admin.ModelAdmin):
    list_display = ("run", "sequence", "event_type", "title", "created_at")
    list_filter = ("event_type",)
    search_fields = ("title", "detail", "run__project__title")
    readonly_fields = ("created_at",)


@admin.register(Evidence)
class EvidenceAdmin(admin.ModelAdmin):
    list_display = ("title", "run", "source_type", "tier", "stance", "publisher", "created_at")
    list_filter = ("tier", "stance", "source_type")
    search_fields = ("title", "excerpt", "url", "run__project__title")
    readonly_fields = ("content_hash", "created_at")


@admin.register(Claim)
class ClaimAdmin(admin.ModelAdmin):
    list_display = ("text", "run", "status", "confidence", "order")
    list_filter = ("status", "confidence")
    search_fields = ("text", "rationale")
    filter_horizontal = ("supporting_evidence", "opposing_evidence")


@admin.register(Verdict)
class VerdictAdmin(admin.ModelAdmin):
    list_display = ("run", "key", "headline", "is_fragile", "created_at")
    list_filter = ("key", "is_fragile")


@admin.register(MinimumPath)
class MinimumPathAdmin(admin.ModelAdmin):
    list_display = ("run", "deliverable", "cost_low", "cost_high", "duration_days_low", "duration_days_high")


@admin.register(PracticeRecord)
class PracticeRecordAdmin(admin.ModelAdmin):
    list_display = ("project", "owner", "actual_cost", "actual_days", "created_at")
    search_fields = ("project__title", "outcome_summary")


@admin.register(Debrief)
class DebriefAdmin(admin.ModelAdmin):
    list_display = ("practice", "decision", "created_at")
    list_filter = ("decision",)


@admin.register(ShareLink)
class ShareLinkAdmin(admin.ModelAdmin):
    list_display = ("project", "created_by", "expires_at", "revoked_at", "created_at")
    search_fields = ("project__title", "created_by__username")
    readonly_fields = ("token", "snapshot", "created_at")


@admin.register(ApiUsage)
class ApiUsageAdmin(admin.ModelAdmin):
    list_display = ("provider", "model", "operation", "run", "prompt_tokens", "completion_tokens", "latency_ms", "success", "created_at")
    list_filter = ("provider", "model", "operation", "success")
    readonly_fields = ("created_at",)


@admin.register(PromptVersion)
class PromptVersionAdmin(admin.ModelAdmin):
    list_display = ("key", "name", "version", "is_active", "updated_at")
    list_filter = ("key", "is_active")


@admin.register(DataSourceConfig)
class DataSourceConfigAdmin(admin.ModelAdmin):
    list_display = ("name", "key", "enabled", "status", "last_checked_at", "updated_at")
    list_filter = ("enabled", "status")


@admin.register(VerifiedDossier)
class VerifiedDossierAdmin(admin.ModelAdmin):
    list_display = ("title", "canonical_url", "verified_at", "updated_at")
    search_fields = ("title", "canonical_url")
    readonly_fields = ("created_at", "updated_at")


@admin.register(EvidenceConflict)
class EvidenceConflictAdmin(admin.ModelAdmin):
    list_display = ("run", "severity", "summary")
    list_filter = ("severity",)


@admin.register(AuditLog)
class AuditLogAdmin(admin.ModelAdmin):
    list_display = ("actor", "action", "target_type", "target_id", "created_at")
    list_filter = ("action", "target_type")
    search_fields = ("actor__username", "target_id")
    readonly_fields = ("actor", "action", "target_type", "target_id", "detail", "created_at")
