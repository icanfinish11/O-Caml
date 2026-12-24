from __future__ import annotations

import logging
from hashlib import sha256
from urllib.parse import urlparse

import requests
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from workbench.models import Evidence, Project, ProjectUpload, ResearchEvent, ResearchRun, VerifiedDossier

from . import sources as source_service
from .ai import AIResponseError, AIServiceUnavailable
from .content_analysis import apply_content_profile, build_content_profile
from .evidence_visuals import save_visual_frames
from .query_planning import plan_ai_search_queries
from .reporting import evaluate_evidence_gate, persist_report, synthesize_report
from .search import SearchCandidate, canonical_url, discover_search_candidates
from .sources import SourceDocument
from .video import VideoContentUnavailable, extract_uploaded_transcript, extract_video_content_local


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
    return {"fast": 3, "standard": 5, "deep": 8}.get(depth, 5)


def _create_search_lead(run: ResearchRun, candidate: SearchCandidate) -> Evidence:
    snippet = candidate.snippet.strip() or candidate.title
    excerpt = f"搜索摘要（未核实，不得作为事实依据）：{snippet}"
    fingerprint = sha256(f"{candidate.url}\n{snippet}".encode("utf-8")).hexdigest()
    return Evidence.objects.create(
        run=run,
        title=f"线索：{candidate.title}",
        url=candidate.url,
        source_type="search_snippet",
        tier=4,
        stance=Evidence.Stance.NEUTRAL,
        excerpt=excerpt[:1400],
        locator=f"{candidate.provider} rank={candidate.rank + 1}",
        publisher=(urlparse(candidate.url).hostname or "web").removeprefix("www."),
        content_hash=fingerprint,
        is_direct=False,
        independence_key=f"lead:{candidate.url}",
        metadata={
            "needs_verification": True,
            "provider": candidate.provider,
            "query": candidate.query,
            "rank": candidate.rank + 1,
        },
    )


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

        direct_urls = list(run.project.input_urls or [])
        documents: list[SourceDocument] = []
        max_sources = max(1, settings.RESEARCH_MAX_SOURCES)
        upload_id = (run.constraints_snapshot or {}).get("upload_id")
        upload = ProjectUpload.objects.filter(pk=upload_id, project=run.project).first() if upload_id else None
        product_note = (run.project.product_note or "").strip()
        if upload:
            run.current_stage = "读取用户上传的材料"
            run.progress = 10
            run.save(update_fields=["current_stage", "progress"])
            emit_event(
                run,
                ResearchEvent.EventType.PLAN,
                "从上传文件提取视频正文",
                f"{upload.get_kind_display()}：{upload.original_name}。本次不再依赖平台下载。",
            )
            local_path = upload.file.path
            if upload.kind == ProjectUpload.Kind.TRANSCRIPT:
                extraction = extract_uploaded_transcript(local_path, upload.original_name, upload.original_name)
            else:
                extraction = extract_video_content_local(
                    local_path,
                    upload.original_name,
                    original_name=upload.original_name,
                    source_context=(
                        f"{run.project.title}\n{run.project.input_text}"
                        + (f"\n用户补充说明（仅用户陈述）:{product_note}" if product_note else "")
                    ),
                    run=run,
                )
            upload_key = "upload:" + sha256(
                f"{upload.pk}:{upload.original_name}:{local_path}".encode("utf-8")
            ).hexdigest()[:20]
            document = source_service.document_from_video_extraction(extraction, independence_key=upload_key)
            upload_evidence = Evidence.objects.create(run=run, **document.as_evidence_kwargs())
            save_visual_frames(upload_evidence, extraction.visual_frames)
            documents.append(document)
            upload.processed_at = timezone.now()
            upload.save(update_fields=["processed_at"])
            emit_event(
                run,
                ResearchEvent.EventType.EVIDENCE,
                f"上传材料提取成功：{extraction.method}",
                f"{extraction.transcript_chars} 字转写 · 画面 OCR {'已执行' if extraction.ocr_attempted else '未执行'} · 时长 {extraction.duration:.1f} 秒",
                {"method": extraction.method, "duration": extraction.duration},
            )

        reference_report_data: dict | None = None
        reference_evidence_items: list[Evidence] = []
        if direct_urls:
            cached_urls = []
            for url in direct_urls:
                dossier = VerifiedDossier.objects.filter(canonical_url=canonical_url(url)).first()
                if not dossier:
                    continue
                cached_urls.append(url)
                for item in dossier.evidence or []:
                    payload = dict(item)
                    payload["metadata"] = {
                        **(payload.get("metadata") or {}),
                        "verified_dossier": True,
                        "dossier_id": dossier.pk,
                    }
                    evidence_item = Evidence.objects.create(run=run, **payload)
                    reference_evidence_items.append(evidence_item)
                if dossier.report_data:
                    reference_report_data = dossier.report_data
                emit_event(
                    run,
                    ResearchEvent.EventType.PLAN,
                    f"载入已核验参考档案：{dossier.title}",
                    f"已复用 {len(dossier.evidence or [])} 条可核验证据；不会再因平台临时风控用无关搜索替代视频内容。",
                    {"dossier_id": dossier.pk, "has_reference_report": bool(dossier.report_data)},
                )
            direct_urls = [url for url in direct_urls if url not in cached_urls]

        direct_capacity = 0 if reference_report_data else max(0, max_sources - len(documents))
        direct_urls_limited = direct_urls[:direct_capacity]
        if direct_urls_limited:
            run.current_stage = "读取你提供的来源"
            run.progress = 16
            run.save(update_fields=["current_stage", "progress"])

            def handle_progress(index: int, url: str, document: SourceDocument | None, error: str) -> None:
                if document:
                    evidence_item = Evidence.objects.create(run=run, **document.as_evidence_kwargs())
                    save_visual_frames(evidence_item, document.visual_frames)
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
                progress = min(38, 16 + int(index / max(1, len(direct_urls_limited)) * 22))
                run.progress = progress
                run.current_stage = f"已处理 {index}/{len(direct_urls_limited)} 个指定来源"
                run.save(update_fields=["progress", "current_stage"])

            existing_documents = list(documents)
            direct_documents = source_service.fetch_source_documents(
                direct_urls_limited,
                max_sources=direct_capacity,
                on_progress=handle_progress,
                extract_video=not bool(upload),
                run=run,
                source_context=product_note,
            )
            documents = existing_documents + direct_documents

        has_video_evidence = any(
            item.source_type == "video_content"
            or (item.metadata or {}).get("visual_analysis")
            for item in run.evidence_items.all()
        )
        content_profile: dict | None = build_content_profile(run) if has_video_evidence else None
        if content_profile:
            profile = content_profile["profile"]
            limitations = "；".join(profile.get("limitations") or [])
            emit_event(
                run,
                ResearchEvent.EventType.EVIDENCE,
                f"识别作品品类：{profile.get('label')}",
                (profile.get("summary") or "") + (f" 限制：{limitations}" if limitations else ""),
                {
                    "key": profile.get("key"),
                    "confidence": profile.get("confidence"),
                    "ai_generation_status": profile.get("ai_generation_status"),
                    "production_steps": len(content_profile.get("production_route") or []),
                },
            )

        if _cancelled(run):
            _finish_cancelled(run)
            return run

        remaining_capacity = 0 if reference_report_data else max(0, max_sources - len(documents))
        if remaining_capacity > 0:
            run.current_stage = "扩展检索相关案例与反证"
            run.progress = max(run.progress, 43)
            run.save(update_fields=["current_stage", "progress"])
            seed_titles = [document.title for document in documents[:3]]
            extra_queries: list[str] = []
            if settings.DEEPSEEK_API_KEY:
                try:
                    extra_queries = plan_ai_search_queries(
                        input_text=run.project.input_text,
                        category=run.project.category,
                        depth=run.depth,
                        seed_titles=seed_titles,
                        run=run,
                        content_profile=content_profile,
                    )
                except (AIServiceUnavailable, AIResponseError):
                    emit_event(
                        run,
                        ResearchEvent.EventType.SYSTEM,
                        "查询规划降级为规则模板",
                        "模型暂时不可用；继续使用本地查询扩展，不影响取证与证据门槛。",
                    )
                if extra_queries:
                    emit_event(
                        run,
                        ResearchEvent.EventType.PLAN,
                        f"模型补充 {len(extra_queries)} 条跨语言检索",
                        "这些只是查询词，不是事实或结论；所有命中结果仍要打开正文核验。",
                    )
            if content_profile and content_profile.get("profile", {}).get("key") in {"2d_aigc", "2d_animation"}:
                profile_queries = [
                    "2D AI animation ComfyUI Seedance workflow",
                    "AI animation first last frame workflow cost",
                ]
                extra_queries = list(dict.fromkeys(extra_queries + profile_queries))
            discovery = discover_search_candidates(
                run.project.input_text,
                run.project.category,
                run.depth,
                seed_titles=seed_titles,
                existing_urls=direct_urls,
                extra_queries=extra_queries,
            )
            run.search_plan = discovery.queries
            run.search_stats = dict(discovery.stats or {})
            run.save(update_fields=["search_plan", "search_stats"])
            if discovery.queries:
                emit_event(
                    run,
                    ResearchEvent.EventType.PLAN,
                    f"生成 {len(discovery.queries)} 条扩展检索",
                    "覆盖常规资料、官方文档、失败复盘与实践评测；搜索只负责发现候选，正文另行核验。",
                    {"queries": discovery.queries},
                )
            else:
                emit_event(
                    run,
                    ResearchEvent.EventType.SYSTEM,
                    "输入中没有足够的检索词",
                    "无法扩展检索；系统不会用模型记忆伪造案例。",
                )
            if discovery.candidates:
                emit_event(
                    run,
                    ResearchEvent.EventType.PLAN,
                    f"发现 {len(discovery.candidates)} 个补充候选",
                    "候选来自通用搜索、官方文档与 GitHub；打开正文后才进入证据池。",
                )
                lead_limit = {"fast": 2, "standard": 4, "deep": 6}.get(run.depth, 4)
                supplement_added = 0
                leads_added = 0
                search_failed = 0
                session = requests.Session()
                try:
                    for candidate_index, candidate in enumerate(discovery.candidates, start=1):
                        if supplement_added >= remaining_capacity:
                            break
                        if _cancelled(run):
                            _finish_cancelled(run)
                            return run
                        try:
                            document = source_service.ingest_url(
                                candidate.url,
                                session=session,
                                extract_video=False,
                            )
                        except Exception as exc:
                            search_failed += 1
                            if leads_added < lead_limit:
                                _create_search_lead(run, candidate)
                                leads_added += 1
                                emit_event(
                                    run,
                                    ResearchEvent.EventType.WARNING,
                                    f"仅取得未核实线索：{candidate.title}",
                                    f"{candidate.provider} · 原页读取失败：{str(exc)[:180]}。该线索不计入判决门槛。",
                                    {"url": candidate.url, "provider": candidate.provider},
                                )
                        else:
                            document.metadata = {
                                **(document.metadata or {}),
                                "discovered_by": candidate.provider,
                                "search_query": candidate.query,
                                "search_rank": candidate.rank + 1,
                            }
                            Evidence.objects.create(run=run, **document.as_evidence_kwargs())
                            documents.append(document)
                            supplement_added += 1
                            emit_event(
                                run,
                                ResearchEvent.EventType.EVIDENCE,
                                f"补充 T{document.tier} 来源：{document.title}",
                                f"{document.publisher} · 由 {candidate.provider} 发现并已打开正文",
                                {
                                    "url": document.url,
                                    "source_type": document.source_type,
                                    "tier": document.tier,
                                    "provider": candidate.provider,
                                },
                            )
                        denominator = max(1, min(len(discovery.candidates), remaining_capacity + lead_limit))
                        run.progress = min(60, 45 + int(min(candidate_index, denominator) / denominator * 15))
                        run.current_stage = (
                            f"补充来源 {supplement_added}/{remaining_capacity} · 未核实线索 {leads_added}"
                        )
                        run.save(update_fields=["progress", "current_stage"])
                finally:
                    session.close()
                stats = dict(run.search_stats or {})
                stats.update(
                    {
                        "supplement_added": supplement_added,
                        "leads_added": leads_added,
                        "search_failed": search_failed,
                    }
                )
                run.search_stats = stats
                run.save(update_fields=["search_stats", "progress", "current_stage"])
            else:
                emit_event(
                    run,
                    ResearchEvent.EventType.SYSTEM,
                    "扩展检索未返回候选",
                    "系统不会用模型记忆补齐案例，将按已取得的正文证据判断是否达到门槛。",
                )

        if not direct_urls and not any(item.source_type != "search_snippet" for item in run.evidence_items.all()):
            emit_event(
                run,
                ResearchEvent.EventType.WARNING,
                "没有取得可核验正文",
                "系统已尝试自动检索；只有搜索摘要时仍不能给出明确判决。",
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
            if reference_report_data:
                run.model_used = "verified_reference"
                run.save(update_fields=["model_used"])
                report_data = reference_report_data
            else:
                report_data = synthesize_report(run, content_profile=content_profile)
            if content_profile:
                report_data = apply_content_profile(report_data, content_profile)
            verdict = persist_report(
                run,
                report_data,
                evidence_items_override=reference_evidence_items if reference_report_data else None,
            )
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
    except VideoContentUnavailable as exc:
        run.refresh_from_db()
        run.status = ResearchRun.Status.NEEDS_INPUT
        run.current_stage = "视频内容未读取，等待上传材料"
        run.blocking_issue = exc.to_dict()
        run.error_message = exc.message
        run.finished_at = timezone.now()
        run.save(
            update_fields=[
                "status",
                "current_stage",
                "blocking_issue",
                "error_message",
                "finished_at",
            ]
        )
        attempts = "；".join(exc.attempts[:6])
        emit_event(
            run,
            ResearchEvent.EventType.WARNING,
            "未读取到视频内容，已停止分析",
            f"{exc.message} {attempts}。未执行后续搜索、模型判决或报告生成，请上传视频、音频或字幕文字稿。"[:1200],
            {"code": exc.code, "attempts": exc.attempts},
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
