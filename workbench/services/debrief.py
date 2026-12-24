from __future__ import annotations

import json

from django.utils import timezone

from workbench.models import Debrief, PracticeRecord, ShareLink

from .ai import AIResponseError, AIServiceUnavailable, accumulate_ai_usage, chat_json


SYSTEM_PROMPT = """你是 O-Caml 的实践复盘员。你只能根据给出的原判决、最低路径和用户实际结果复盘，不能编造外部反馈。
语气直接、克制、像有经验的负责人。承认真正取得的成果，也指出哪项原假设被现实推翻。
输出合法 JSON 对象，不要 Markdown。"""


def _fallback_debrief(practice: PracticeRecord) -> dict:
    run = practice.run
    path = getattr(run, "minimum_path", None)
    budget_high = float(path.cost_high) if path else 0.0
    actual_cost = float(practice.actual_cost or 0)
    actual_days = practice.actual_days or 0
    days_high = path.duration_days_high if path else 0
    overspent = budget_high > 0 and actual_cost > budget_high * 1.5
    overtime = days_high > 0 and actual_days > days_high * 1.5
    decision = "pivot" if overspent or overtime or practice.followed_stop_condition is False else "continue"
    return {
        "what_expected": f"按原最低路径，预计在 {days_high or '未知'} 天内用不超过 {budget_high or '未知'} 元得到一个可展示成果。",
        "what_happened": practice.outcome_summary,
        "why": "自动模型暂不可用，只能根据实际成本、耗时与是否触发停止条件做保守比较，不能推断更深原因。",
        "decision": decision,
        "summary": "这是规则型复盘。请先复核成本与周期偏差，再决定是否继续追加投入。",
    }


def build_debrief(practice: PracticeRecord) -> Debrief:
    run = practice.run
    verdict = getattr(run, "verdict", None)
    path = getattr(run, "minimum_path", None)
    context = {
        "project": practice.project.title,
        "original_input": practice.project.input_text[:1500],
        "original_verdict": {
            "key": verdict.key if verdict else "",
            "headline": verdict.headline if verdict else "",
            "summary": verdict.summary if verdict else "",
        },
        "minimum_path": {
            "deliverable": path.deliverable if path else "",
            "cost_low": str(path.cost_low) if path else "",
            "cost_high": str(path.cost_high) if path else "",
            "duration_days_low": path.duration_days_low if path else None,
            "duration_days_high": path.duration_days_high if path else None,
            "stop_conditions": path.stop_conditions if path else [],
        },
        "practice": {
            "actual_cost": str(practice.actual_cost) if practice.actual_cost is not None else "未填写",
            "actual_days": practice.actual_days,
            "deliverable_url": practice.deliverable_url,
            "outcome_summary": practice.outcome_summary,
            "feedback": practice.feedback,
            "followed_stop_condition": practice.followed_stop_condition,
        },
    }
    schema = {
        "what_expected": "原先的预期",
        "what_happened": "实际发生了什么",
        "why": "为什么出现差异",
        "decision": "continue|stop|pivot",
        "summary": "精炼裁决",
    }
    try:
        result = chat_json(
            system_prompt=SYSTEM_PROMPT,
            user_prompt="复盘材料：\n" + json.dumps(context, ensure_ascii=False) + "\n按此结构返回：" + json.dumps(schema, ensure_ascii=False),
            operation="practice_debrief",
            run=run,
            max_tokens=1600,
        )
        data = result.data
        accumulate_ai_usage(run, result)
    except (AIServiceUnavailable, AIResponseError):
        data = _fallback_debrief(practice)

    decision = data.get("decision")
    if decision not in {choice.value for choice in Debrief.Decision}:
        decision = Debrief.Decision.PIVOT
    debrief, _ = Debrief.objects.update_or_create(
        practice=practice,
        defaults={
            "what_expected": str(data.get("what_expected") or "")[:4000],
            "what_happened": str(data.get("what_happened") or practice.outcome_summary)[:4000],
            "why": str(data.get("why") or "")[:4000],
            "decision": decision,
            "summary": str(data.get("summary") or "")[:4000],
        },
    )
    return debrief


def freeze_report_snapshot(run) -> dict:
    verdict = getattr(run, "verdict", None)
    path = getattr(run, "minimum_path", None)
    return {
        "generated_at": timezone.now().isoformat(),
        "project": {"title": run.project.title, "category": run.project.get_category_display()},
        "input_text": run.project.input_text,
        "product_note": run.project.product_note,
        "mode": run.get_mode_display(),
        "depth": run.get_depth_display(),
        "search_plan": run.search_plan,
        "search_stats": run.search_stats,
        "verdict": {
            "key": verdict.key if verdict else "insufficient",
            "headline": verdict.headline if verdict else "证据不足",
            "summary": verdict.summary if verdict else "",
            "conditions": verdict.conditions if verdict else [],
            "confidence_note": verdict.confidence_note if verdict else "",
            "coverage_note": verdict.coverage_note if verdict else "",
            "strengths": verdict.strengths if verdict else [],
            "counterarguments": verdict.counterarguments if verdict else [],
            "failure_modes": verdict.failure_modes if verdict else [],
            "deep_analysis": verdict.deep_analysis if verdict else {},
            "is_fragile": verdict.is_fragile if verdict else True,
        },
        "claims": [
            {
                "text": claim.text,
                "status": claim.get_status_display(),
                "confidence": claim.get_confidence_display(),
                "rationale": claim.rationale,
                "supporting": [
                    {"title": item.title, "url": item.url, "tier": item.tier}
                    for item in claim.supporting_evidence.all()
                ],
                "opposing": [
                    {"title": item.title, "url": item.url, "tier": item.tier}
                    for item in claim.opposing_evidence.all()
                ],
            }
            for claim in run.claims.all()
        ],
        "evidence": [
            {
                "title": item.title,
                "url": item.url,
                "publisher": item.publisher,
                "source_type": item.source_type,
                "tier": item.tier,
                "excerpt": item.excerpt,
                "locator": item.locator,
                "is_lead": item.source_type == "search_snippet",
                "visuals": [
                    {
                        "id": visual.pk,
                        "time_label": visual.time_label,
                        "timestamp_seconds": visual.timestamp_seconds,
                        "width": visual.width,
                        "height": visual.height,
                        "caption": visual.caption,
                    }
                    for visual in list(item.visuals.all())[:4]
                ],
            }
            for item in run.evidence_items.all()
        ],
        "minimum_path": {
            "deliverable": path.deliverable if path else "",
            "cost_low": str(path.cost_low) if path else "0",
            "cost_high": str(path.cost_high) if path else "0",
            "duration_days_low": path.duration_days_low if path else 0,
            "duration_days_high": path.duration_days_high if path else 0,
            "steps": path.steps if path else [],
            "stop_conditions": path.stop_conditions if path else [],
            "questions": path.questions if path else [],
            "if_then": path.if_then if path else [],
        },
    }
