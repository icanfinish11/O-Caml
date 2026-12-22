from __future__ import annotations

import logging
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from workbench.models import Evidence, Project, ResearchEvent, ResearchRun

from .reporting import evaluate_evidence_gate, persist_report, synthesize_report
from .search import discover_project_urls
from .sources import SourceDocument, fetch_source_documents


logger = logging.getLogger(__name__)


def emit_event(
    run: ResearchRun,
    event_type: str,
    title: str,
    detail: str = "",
    payload: dict | None = None,
) -> ResearchEvent:
    last = run.events.order_by("-sequence").values_list("sequence", flat=True).first() or 0
    return ResearchEvent.objects.create(
        run=run,
        sequence=last + 1,
        event_type=event_type,
        title=title[:160],
        detail=detail,
        payload=payload or {},
    )


def depth_source_goal(depth: str) -> int:
    return {"fast": 2, "standard": 4, "deep": 6}.get(depth, 4)


def _cancelled(run: ResearchRun) -> bool:
    run.refresh_from_db(fields=["cancel_requested", "status"])
    return run.cancel_requested or run.status == ResearchRun.Status.CANCELLED


def _finish_cancelled(run: ResearchRun) -> None:
    run.status = ResearchRun.Status.CANCELLED
    run.current_stage = "任务已取消"
    run.finished_at = timezone.now()
    run.save(update_fields=["status", "current_stage", "finished_at"])
    emit_event(run, ResearchEvent.EventType.SYSTEM, "研究已取消", "系统已停止后续外部调用。")


def process_run(run_id: int) -> ResearchRun:
    run = ResearchRun.objects.select_related("project", "initiated_by").get(pk=run_id)
    if run.status != ResearchRun.Status.QUEUED:
        return run

    run.status = ResearchRun.Status.RESEARCHING
    run.started_at = timezone.now()
    run.progress = 6
    run.current_stage = "拆解问题与取证范围"
    run.save(update_fields=["status", "started_at", "progress", "current_stage"])
    emit_event(
        run,
        ResearchEvent.EventType.PLAN,
        "建立校准范围",
        f"模式：{run.get_mode_display()}；深度：{run.get_depth_display()}。先取证，再判决。",
    )

    try:
        if _cancelled(run):
            _finish_cancelled(run)
            return run

        urls = list(run.project.input_urls or [])
        if not urls:
            discovered, discover_note = discover_project_urls(
                run.project.input_text,
                run.project.category,
                run.depth,
            )
            if discovered:
                urls = discovered
                run.project.input_urls = discovered
                run.project.save(update_fields=["input_urls"])
                emit_event(
                    run,
                    ResearchEvent.EventType.PLAN,
                    f"自动发现 {len(discovered)} 个公开仓库候选",
                    "这些仓库只算案例与实现样本，不直接证明需求、销量或成功概率。",
                )
            elif discover_note:
                emit_event(
                    run,
                    ResearchEvent.EventType.SYSTEM,
                    "自动发现未取得候选",
                    discover_note + "；系统不会用模型记忆补齐案例。",
                )
        documents: list[SourceDocument] = []
        if urls:
            run.current_stage = "读取并核验来源"
            run.progress = 18
            run.save(update_fields=["current_stage", "progress"])

            def handle_progress(index: int, url: str, document: SourceDocument | None, error: str) -> None:
                if document:
                    Evidence.objects.create(run=run, **document.as_evidence_kwargs())
                    documents.append(document)
                    emit_event(
                        run,
                        ResearchEvent.EventType.EVIDENCE,
                        f"取得 T{document.tier} 来源：{document.title}",
                        f"{document.publisher} · {document.locator}",
                        {"url": document.url, "source_type": document.source_type, "tier": document.tier},
                    )
                else:
                    emit_event(
                        run,
                        ResearchEvent.EventType.WARNING,
                        "来源读取失败",
                        f"{url}：{error[:300]}",
                        {"url": url},
                    )
                progress = min(52, 18 + int(index / max(1, len(urls[: settings.RESEARCH_MAX_SOURCES])) * 34))
                run.progress = progress
                run.current_stage = f"已处理 {index}/{min(len(urls), settings.RESEARCH_MAX_SOURCES)} 个来源"
                run.save(update_fields=["progress", "current_stage"])

            documents = fetch_source_documents(urls, on_progress=handle_progress)
        else:
            emit_event(
                run,
                ResearchEvent.EventType.WARNING,
                "没有可读取的链接",
                "输入中没有公开链接；当前免密钥自动发现仅覆盖软件/AI 应用的 GitHub 仓库。系统不会用模型记忆伪造案例，将按证据不足处理。",
            )

        if _cancelled(run):
            _finish_cancelled(run)
            return run

        run.status = ResearchRun.Status.VERIFYING
        run.progress = 62
        run.current_stage = "核验独立性、等级与反证"
        run.save(update_fields=["status", "progress", "current_stage"])
        gate = evaluate_evidence_gate(run)
        if gate.passed:
            emit_event(run, ResearchEvent.EventType.PLAN, "证据门槛已通过", gate.note)
        else:
            emit_event(
                run,
                ResearchEvent.EventType.WARNING,
                "证据门槛未通过",
                gate.note + " 系统可以拆解问题，但不能给出“能做/不能做”的确定判决。",
            )

        if _cancelled(run):
            _finish_cancelled(run)
            return run

        run.status = ResearchRun.Status.DRAFTING
        run.progress = 79
        run.current_stage = "整理证据矩阵与最小路径"
        run.save(update_fields=["status", "progress", "current_stage"])

        with transaction.atomic():
            report_data = synthesize_report(run)
            verdict = persist_report(run, report_data)
            run.refresh_from_db()
            run.status = ResearchRun.Status.COMPLETED
            run.progress = 100
            run.current_stage = "判决已形成"
            run.finished_at = timezone.now()
            run.save(
                update_fields=[
                    "status",
                    "progress",
                    "current_stage",
                    "finished_at",
                    "prompt_tokens",
                    "completion_tokens",
                    "model_used",
                    "actual_cost",
                ]
            )
            emit_event(
                run,
                ResearchEvent.EventType.VERDICT,
                verdict.headline,
                verdict.summary,
                {"verdict_key": verdict.key, "tone": verdict.tone},
            )
        return run
    except Exception as exc:
        logger.exception("Research run %s failed", run_id)
        run.refresh_from_db()
        run.status = ResearchRun.Status.FAILED
        run.current_stage = "研究失败"
        run.error_message = "研究流程发生内部错误。已保留已取得证据，可在项目页重新发起。"
        run.finished_at = timezone.now()
        run.save(update_fields=["status", "current_stage", "error_message", "finished_at"])
        emit_event(
            run,
            ResearchEvent.EventType.WARNING,
            "研究流程中断",
            "已保留已取得证据；管理员可查看后台日志定位原因。",
        )
        return run


def cancel_run(run: ResearchRun) -> None:
    if run.is_terminal:
        return
    if run.status == ResearchRun.Status.QUEUED:
        run.status = ResearchRun.Status.CANCELLED
        run.cancel_requested = True
        run.current_stage = "任务已取消"
        run.finished_at = timezone.now()
        run.save(update_fields=["status", "cancel_requested", "current_stage", "finished_at"])
        emit_event(run, ResearchEvent.EventType.SYSTEM, "研究已取消", "任务尚未开始，因此没有产生外部调用。")
    else:
        run.cancel_requested = True
        run.current_stage = "将在当前步骤结束后取消"
        run.save(update_fields=["cancel_requested", "current_stage"])
        emit_event(run, ResearchEvent.EventType.SYSTEM, "已请求取消", "系统会在当前外部请求结束后停止。")
