from __future__ import annotations

import re
from datetime import timedelta
from urllib.parse import urlparse

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import authenticate, login
from django.contrib.auth.decorators import login_required, user_passes_test
from django.contrib.auth.models import User
from django.db import connection
from django.db.models import Count, Sum
from django.http import FileResponse, Http404, HttpResponseNotModified, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from .forms import (
    InviteCreateForm,
    LoginForm,
    PracticeRecordForm,
    ProfileForm,
    ProjectCreateForm,
    ProjectUploadForm,
    RegisterForm,
    ShareLinkForm,
)
from .models import (
    ApiUsage,
    AuditLog,
    DataSourceConfig,
    Debrief,
    Evidence,
    EvidenceVisual,
    InviteCode,
    PracticeRecord,
    Project,
    ProjectUpload,
    ResearchEvent,
    ResearchRun,
    ShareLink,
    Verdict,
)
from .services.debrief import build_debrief, freeze_report_snapshot
from .services.research import cancel_run, depth_source_goal, emit_event
from .services.sources import extract_urls


def _audit(user, action: str, target_type: str, target_id, detail: dict | None = None):
    AuditLog.objects.create(
        actor=user if getattr(user, "is_authenticated", False) else None,
        action=action,
        target_type=target_type,
        target_id=str(target_id),
        detail=detail or {},
    )


def _owned_project(request, pk: int) -> Project:
    return get_object_or_404(Project, pk=pk, owner=request.user)


def _owned_run(request, pk: int) -> ResearchRun:
    return get_object_or_404(ResearchRun.objects.select_related("project"), pk=pk, project__owner=request.user)


def _project_title(text: str) -> str:
    lines = [
        re.sub(r"https?://\S+", "", line).strip(" -—·:：")
        for line in text.splitlines()
    ]
    candidate = next((line for line in lines if len(line) >= 4), "")
    if candidate:
        return candidate[:70] + ("…" if len(candidate) > 70 else "")
    urls = extract_urls(text)
    if urls:
        parsed = urlparse(urls[0])
        return f"链接拆解 · {parsed.hostname or '来源'}"
    return f"未命名校准 · {timezone.localtime():%m月%d日}"


def _infer_category(text: str) -> str:
    lowered = text.lower()
    if any(word in lowered for word in ["手办", "3d打印", "3d 打印", "周边", "开模", "树脂", "figure"]):
        return Project.Category.CREATOR_GOODS
    if any(word in lowered for word in ["github", "软件", "网站", "网页", "小程序", "saas", "工具"]):
        return Project.Category.SOFTWARE
    if any(word in lowered for word in ["ai应用", "ai 应用", "agent", "智能体", "自动化"]):
        return Project.Category.AI_APPLICATION
    if any(word in lowered for word in ["视频", "动画", "短片", "电影", "插画", "bilibili", "youtube", "分镜"]):
        return Project.Category.DIGITAL_CONTENT
    return Project.Category.GENERAL


def _display_name(user: User) -> str:
    profile = getattr(user, "workbench_profile", None)
    return (profile.display_name if profile and profile.display_name else user.get_username())


def login_view(request):
    if request.user.is_authenticated:
        return redirect("workbench:home")
    form = LoginForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        user = authenticate(request, username=form.cleaned_data["username"], password=form.cleaned_data["password"])
        if user:
            login(request, user)
            _audit(user, "login", "user", user.pk)
            next_url = request.GET.get("next") or request.POST.get("next")
            if next_url and next_url.startswith("/") and not next_url.startswith("//"):
                return redirect(next_url)
            return redirect("workbench:home")
        form.add_error(None, "账号或密码不正确。")
    return render(request, "workbench/auth/login.html", {"form": form, "next": request.GET.get("next", "")})


def register_view(request):
    if request.user.is_authenticated:
        return redirect("workbench:home")
    form = RegisterForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        user = form.save()
        login(request, user)
        _audit(user, "register_with_invite", "user", user.pk)
        messages.success(request, "账号已建立。先把个人条件写清楚，判决才不会脱离真实处境。")
        return redirect("workbench:profile")
    return render(request, "workbench/auth/register.html", {"form": form})


@login_required
def home(request):
    form = ProjectCreateForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        profile = request.user.workbench_profile
        text = form.cleaned_data["input_text"]
        product_note = (form.cleaned_data.get("product_note") or "").strip()
        urls = extract_urls(text)
        category = form.cleaned_data.get("category") or _infer_category(f"{text}\n{product_note}")
        mode = form.cleaned_data["mode"]
        depth = form.cleaned_data["depth"]
        project = Project.objects.create(
            owner=request.user,
            title=_project_title(text),
            input_text=text,
            product_note=product_note,
            input_urls=urls,
            category=category,
        )
        run = ResearchRun.objects.create(
            project=project,
            initiated_by=request.user,
            mode=mode,
            depth=depth,
            evidence_goal=depth_source_goal(depth),
            constraints_snapshot=form.build_constraints(profile, urls),
        )
        emit_event(run, ResearchEvent.EventType.PLAN, "任务已进入队列", "后台只有一个研究 Worker，任务会按顺序真实取证。")
        _audit(
            request.user,
            "create_run",
            "research_run",
            run.pk,
            {"mode": mode, "depth": depth, "has_product_note": bool(product_note)},
        )
        return redirect("workbench:run_live", pk=run.pk)

    projects = list(
        Project.objects.filter(owner=request.user, is_archived=False)
        .prefetch_related("runs", "share_links")
        .order_by("-updated_at")[:8]
    )
    recent = []
    for project in projects:
        runs = list(project.runs.all())
        latest = max(runs, key=lambda item: item.created_at) if runs else None
        recent.append({"project": project, "run": latest})
    pending_practice = list(
        Project.objects.filter(
            owner=request.user,
            is_archived=False,
            runs__status=ResearchRun.Status.COMPLETED,
            practices__isnull=True,
        )
        .distinct()
        .order_by("-updated_at")[:4]
    )
    profile = request.user.workbench_profile
    profile_fields = [profile.skills, profile.budget_max, profile.weekly_hours, profile.devices, profile.goals]
    profile_completeness = round(sum(bool(value not in (None, "")) for value in profile_fields) / len(profile_fields) * 100)
    return render(
        request,
        "workbench/home.html",
        {
            "form": form,
            "recent": recent,
            "pending_practice": pending_practice,
            "profile_completeness": profile_completeness,
            "display_name": _display_name(request.user),
        },
    )


@login_required
def run_live(request, pk: int):
    run = _owned_run(request, pk)
    if run.status in {ResearchRun.Status.COMPLETED, ResearchRun.Status.NEEDS_INPUT}:
        return redirect("workbench:project_detail", pk=run.project_id)
    events = list(run.events.all()[:80])
    initial_seq = max((event.sequence for event in events), default=0)
    return render(
        request,
        "workbench/run_live.html",
        {"run": run, "events": events, "initial_seq": initial_seq},
    )


@login_required
@require_GET
def run_status(request, pk: int):
    run = _owned_run(request, pk)
    after = int(request.GET.get("after") or 0)
    events = list(
        run.events.filter(sequence__gt=after).values("sequence", "event_type", "title", "detail", "created_at")
    )
    data = {
        "id": run.pk,
        "status": run.status,
        "status_label": run.get_status_display(),
        "progress": run.progress,
        "stage": run.current_stage,
        "evidence_count": run.verified_evidence_count,
        "lead_count": run.lead_count,
        "error": run.error_message,
        "events": [
            {
                "sequence": item["sequence"],
                "type": item["event_type"],
                "title": item["title"],
                "detail": item["detail"],
                "time": timezone.localtime(item["created_at"]).strftime("%H:%M:%S"),
            }
            for item in events
        ],
    }
    if run.status == ResearchRun.Status.COMPLETED:
        data["next_url"] = reverse("workbench:project_detail", args=[run.project_id])
    elif run.status == ResearchRun.Status.NEEDS_INPUT:
        data["next_url"] = reverse("workbench:project_detail", args=[run.project_id])
    return JsonResponse(data)


@login_required
@require_POST
def run_cancel(request, pk: int):
    run = _owned_run(request, pk)
    cancel_run(run)
    _audit(request.user, "cancel_run", "research_run", run.pk)
    return redirect("workbench:run_live", pk=run.pk)


@login_required
def project_detail(request, pk: int):
    project = _owned_project(request, pk)
    latest = project.runs.select_related("verdict", "minimum_path").order_by("-created_at").first()
    if not latest:
        raise Http404("项目还没有研究任务。")
    if not latest.is_terminal:
        return redirect("workbench:run_live", pk=latest.pk)
    if latest.status == ResearchRun.Status.NEEDS_INPUT:
        return render(
            request,
            "workbench/needs_input.html",
            {
                "project": project,
                "run": latest,
                "issue": latest.blocking_issue or {},
                "upload_form": ProjectUploadForm(),
            },
        )
    verdict = getattr(latest, "verdict", None)
    path = getattr(latest, "minimum_path", None)
    claims = list(latest.claims.prefetch_related("supporting_evidence", "opposing_evidence"))
    evidence = list(latest.evidence_items.prefetch_related("visuals"))
    practices = list(project.practices.select_related("debrief").order_by("-created_at"))
    share_links = list(
        project.share_links.filter(revoked_at__isnull=True).select_related("run").order_by("-created_at")[:5]
    )
    practice_form = PracticeRecordForm()
    share_form = ShareLinkForm()
    return render(
        request,
        "workbench/report.html",
        {
            "project": project,
            "run": latest,
            "verdict": verdict,
            "path": path,
            "claims": claims,
            "evidence": evidence,
            "practices": practices,
            "share_links": share_links,
            "practice_form": practice_form,
            "share_form": share_form,
            "conflicts": latest.conflicts.all(),
            "events": latest.events.all()[:40],
        },
    )


@login_required
@require_POST
def project_rerun(request, pk: int):
    project = _owned_project(request, pk)
    previous = project.runs.order_by("-created_at").first()
    mode = request.POST.get("mode") or (previous.mode if previous else ResearchRun.Mode.COMPREHENSIVE)
    depth = request.POST.get("depth") or (previous.depth if previous else ResearchRun.Depth.STANDARD)
    if mode not in {choice.value for choice in ResearchRun.Mode}:
        mode = ResearchRun.Mode.COMPREHENSIVE
    if depth not in {choice.value for choice in ResearchRun.Depth}:
        depth = ResearchRun.Depth.STANDARD
    run = ResearchRun.objects.create(
        project=project,
        initiated_by=request.user,
        mode=mode,
        depth=depth,
        evidence_goal=depth_source_goal(depth),
        constraints_snapshot=previous.constraints_snapshot if previous else {},
    )
    emit_event(run, ResearchEvent.EventType.PLAN, "重新核验已进入队列", "本次会重新读取当前公开数据，旧报告继续保留。")
    _audit(request.user, "rerun_project", "research_run", run.pk)
    return redirect("workbench:run_live", pk=run.pk)


@login_required
@require_POST
def project_upload(request, pk: int):
    project = _owned_project(request, pk)
    previous = project.runs.order_by("-created_at").first()
    form = ProjectUploadForm(request.POST, request.FILES)
    if not form.is_valid():
        messages.error(request, "上传未保存：" + "；".join(str(error) for errors in form.errors.values() for error in errors))
        return redirect("workbench:project_detail", pk=project.pk)
    uploaded = form.cleaned_data["file"]
    material = ProjectUpload.objects.create(
        project=project,
        uploaded_by=request.user,
        kind=form.upload_kind,
        file=uploaded,
        original_name=uploaded.name[:255],
        content_type=(getattr(uploaded, "content_type", "") or "")[:120],
        size=uploaded.size,
    )
    constraints = dict(previous.constraints_snapshot) if previous else {}
    constraints["upload_id"] = material.pk
    mode = previous.mode if previous else ResearchRun.Mode.COMPREHENSIVE
    depth = previous.depth if previous else ResearchRun.Depth.STANDARD
    run = ResearchRun.objects.create(
        project=project,
        initiated_by=request.user,
        mode=mode,
        depth=depth,
        evidence_goal=depth_source_goal(depth),
        constraints_snapshot=constraints,
    )
    emit_event(
        run,
        ResearchEvent.EventType.PLAN,
        "上传材料已进入队列",
        f"收到 {material.get_kind_display()}：{material.original_name}。系统将直接从上传内容提取，不再依赖平台下载。",
    )
    _audit(request.user, "upload_material", "project_upload", material.pk, {"kind": material.kind, "size": material.size})
    messages.success(request, "上传材料已保存，任务已进入后台处理队列。")
    return redirect("workbench:run_live", pk=run.pk)


@login_required
@require_POST
def project_share_create(request, pk: int):
    project = _owned_project(request, pk)
    run = project.runs.select_related("verdict", "minimum_path").order_by("-created_at").first()
    if not run or run.status != ResearchRun.Status.COMPLETED:
        messages.error(request, "只有已完成的报告才能生成分享链接。")
        return redirect("workbench:project_detail", pk=pk)
    form = ShareLinkForm(request.POST)
    if not form.is_valid():
        messages.error(request, "分享链接有效期无效。")
        return redirect("workbench:project_detail", pk=pk)
    days = form.cleaned_data["expiry_days"]
    share = ShareLink.objects.create(
        project=project,
        run=run,
        created_by=request.user,
        expires_at=timezone.now() + timedelta(days=days) if days else None,
        snapshot=freeze_report_snapshot(run),
    )
    _audit(request.user, "create_share_link", "share_link", share.pk, {"expiry_days": days})
    messages.success(request, "只读链接已生成。你可以随时撤销。")
    return redirect("workbench:project_detail", pk=pk)


@login_required
@require_POST
def share_revoke(request, pk: int):
    share = get_object_or_404(ShareLink, pk=pk, created_by=request.user)
    share.revoked_at = timezone.now()
    share.save(update_fields=["revoked_at"])
    _audit(request.user, "revoke_share_link", "share_link", share.pk)
    messages.success(request, "分享链接已撤销。")
    return redirect("workbench:project_detail", pk=share.project_id)


def share_view(request, token: str):
    share = get_object_or_404(ShareLink.objects.select_related("project"), token=token)
    if not share.is_valid:
        raise Http404("分享链接已失效。")
    return render(request, "workbench/share.html", {"share": share, "snapshot": share.snapshot})


def _evidence_visual_response(request, visual: EvidenceVisual, cache_control: str):
    if not visual.image:
        raise Http404("证据图片不存在。")
    etag_value = (visual.content_hash or f"{visual.pk}-{visual.image.name}")[:48]
    etag = f'"{etag_value}"'
    if request.headers.get("If-None-Match") == etag:
        response = HttpResponseNotModified()
    else:
        response = FileResponse(
            visual.image.open("rb"),
            content_type="image/jpeg",
            filename=f"evidence-frame-{visual.pk}.jpg",
        )
    response["Cache-Control"] = cache_control
    response["ETag"] = etag
    response["X-Content-Type-Options"] = "nosniff"
    return response


@login_required
@require_GET
def evidence_visual(request, pk: int):
    visual = get_object_or_404(
        EvidenceVisual.objects.select_related("evidence__run__project"),
        pk=pk,
    )
    if visual.evidence.run.project.owner_id != request.user.pk:
        raise Http404("证据图片不存在。")
    return _evidence_visual_response(request, visual, "private, max-age=86400")


@require_GET
def share_visual(request, token: str, pk: int):
    share = get_object_or_404(ShareLink, token=token)
    if not share.is_valid:
        raise Http404("分享链接已失效。")
    visual = get_object_or_404(
        EvidenceVisual.objects.select_related("evidence"),
        pk=pk,
        evidence__run_id=share.run_id,
    )
    return _evidence_visual_response(request, visual, "private, max-age=3600")


@login_required
def profile_view(request):
    profile = request.user.workbench_profile
    form = ProfileForm(request.POST or None, instance=profile)
    if request.method == "POST" and form.is_valid():
        obj = form.save(commit=False)
        obj.completed_onboarding = True
        obj.save()
        _audit(request.user, "update_profile", "user_profile", obj.pk)
        messages.success(request, "个人条件已更新，之后的新校准会使用这份基线。")
        return redirect("workbench:profile")
    return render(request, "workbench/profile.html", {"form": form, "profile": profile})


@login_required
def practice_index(request):
    practices = list(
        PracticeRecord.objects.filter(owner=request.user)
        .select_related("project", "run", "debrief")
        .order_by("-created_at")
    )
    return render(request, "workbench/practice_index.html", {"practices": practices})


@login_required
@require_POST
def practice_create(request, run_id: int):
    run = _owned_run(request, run_id)
    if run.status != ResearchRun.Status.COMPLETED:
        raise Http404
    form = PracticeRecordForm(request.POST)
    if not form.is_valid():
        messages.error(request, "实践记录未保存：请检查必填项与数字格式。")
        return redirect("workbench:project_detail", pk=run.project_id)
    practice = form.save(commit=False)
    practice.project = run.project
    practice.run = run
    practice.owner = request.user
    practice.save()
    build_debrief(practice)
    _audit(request.user, "create_practice", "practice", practice.pk, {"run_id": run.pk})
    messages.success(request, "实践结果已提交，系统已生成结构化复盘。")
    return redirect("workbench:practice_detail", pk=practice.pk)


@login_required
def practice_detail(request, pk: int):
    practice = get_object_or_404(
        PracticeRecord.objects.select_related("project", "run", "run__verdict", "run__minimum_path", "debrief"),
        pk=pk,
        owner=request.user,
    )
    return render(request, "workbench/practice_detail.html", {"practice": practice, "debrief": getattr(practice, "debrief", None)})


@login_required
def evidence_index(request):
    queryset = Evidence.objects.filter(run__project__owner=request.user).select_related("run", "run__project")
    tier = request.GET.get("tier")
    source_type = request.GET.get("type")
    if tier in {"1", "2", "3", "4"}:
        queryset = queryset.filter(tier=int(tier))
    if source_type:
        queryset = queryset.filter(source_type=source_type[:32])
    evidence = list(queryset.order_by("-created_at")[:80])
    source_types = sorted(set(queryset.values_list("source_type", flat=True)))
    return render(
        request,
        "workbench/evidence_index.html",
        {"evidence": evidence, "selected_tier": tier, "selected_type": source_type, "source_types": source_types},
    )


def _staff_required(view):
    return user_passes_test(lambda user: user.is_authenticated and user.is_staff)(view)


@_staff_required
def ops_dashboard(request):
    invite_form = InviteCreateForm(request.POST or None)
    if request.method == "POST" and invite_form.is_valid():
        invite = InviteCode.objects.create(
            note=invite_form.cleaned_data["note"],
            created_by=request.user,
            max_uses=invite_form.cleaned_data["max_uses"],
            expires_at=timezone.now() + timedelta(days=invite_form.cleaned_data["valid_days"]),
        )
        _audit(request.user, "create_invite", "invite_code", invite.pk)
        messages.success(request, f"邀请码 {invite.code} 已创建。")
        return redirect("workbench:ops")
    usage = ApiUsage.objects.aggregate(total=Sum("estimated_cost"), prompt=Sum("prompt_tokens"), completion=Sum("completion_tokens"))
    counts = {
        "queued": ResearchRun.objects.filter(status=ResearchRun.Status.QUEUED).count(),
        "active": ResearchRun.objects.filter(
            status__in=[ResearchRun.Status.RESEARCHING, ResearchRun.Status.VERIFYING, ResearchRun.Status.DRAFTING]
        ).count(),
        "failed": ResearchRun.objects.filter(status=ResearchRun.Status.FAILED).count(),
        "completed": ResearchRun.objects.filter(status=ResearchRun.Status.COMPLETED).count(),
        "users": User.objects.count(),
        "evidence": Evidence.objects.count(),
    }
    recent_runs = list(ResearchRun.objects.select_related("project", "initiated_by", "verdict").order_by("-created_at")[:25])
    invites = list(InviteCode.objects.select_related("created_by").order_by("-created_at")[:12])
    recent_usage = list(ApiUsage.objects.select_related("run", "run__project").order_by("-created_at")[:15])
    return render(
        request,
        "workbench/ops/dashboard.html",
        {
            "invite_form": invite_form,
            "counts": counts,
            "usage": usage,
            "recent_runs": recent_runs,
            "invites": invites,
            "recent_usage": recent_usage,
            "sources": DataSourceConfig.objects.all(),
            "costs_configured": settings.DEEPSEEK_INPUT_COST_PER_M > 0 or settings.DEEPSEEK_OUTPUT_COST_PER_M > 0,
        },
    )


@require_GET
def healthz(request):
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()
        return JsonResponse({"status": "ok", "database": "ok"})
    except Exception:
        return JsonResponse({"status": "error", "database": "unavailable"}, status=503)
