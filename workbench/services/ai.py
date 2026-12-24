from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass
from decimal import Decimal

import requests
from django.conf import settings

from workbench.models import ApiUsage, ResearchRun


logger = logging.getLogger(__name__)


class AIServiceUnavailable(RuntimeError):
    pass


class AIResponseError(RuntimeError):
    pass


@dataclass
class AIJSONResult:
    data: dict
    model: str
    prompt_tokens: int
    completion_tokens: int
    latency_ms: int
    estimated_cost: Decimal = Decimal("0")


def accumulate_ai_usage(run: ResearchRun | None, result: AIJSONResult) -> None:
    if run is None:
        return
    run.prompt_tokens += result.prompt_tokens
    run.completion_tokens += result.completion_tokens
    run.model_used = result.model
    run.actual_cost += result.estimated_cost
    run.save(
        update_fields=[
            "prompt_tokens",
            "completion_tokens",
            "model_used",
            "actual_cost",
        ]
    )


def _extract_json(text: str) -> dict:
    cleaned = (text or "").strip()
    cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        value = json.loads(cleaned)
    except json.JSONDecodeError:
        start, end = cleaned.find("{"), cleaned.rfind("}")
        if start < 0 or end <= start:
            raise AIResponseError("模型没有返回可解析的 JSON。")
        try:
            value = json.loads(cleaned[start:end + 1])
        except json.JSONDecodeError as exc:
            raise AIResponseError("模型返回的 JSON 不完整。") from exc
    if not isinstance(value, dict):
        raise AIResponseError("模型返回的 JSON 顶层必须是对象。")
    return value


def chat_json(
    *,
    system_prompt: str,
    user_prompt: str,
    operation: str,
    run: ResearchRun | None = None,
    max_tokens: int = 3600,
    temperature: float = 0.15,
    image_data_urls: list[str] | None = None,
) -> AIJSONResult:
    api_key = settings.DEEPSEEK_API_KEY
    if not api_key:
        raise AIServiceUnavailable("未配置 DEEPSEEK_API_KEY。")

    started = time.perf_counter()
    model = settings.DEEPSEEK_MODEL
    if image_data_urls:
        user_content: str | list[dict] = [{"type": "text", "text": user_prompt}]
        user_content.extend(
            {
                "type": "image_url",
                "image_url": {"url": image_url, "detail": "low"},
            }
            for image_url in image_data_urls
            if isinstance(image_url, str) and image_url.startswith("data:image/")
        )
    else:
        user_content = user_prompt

    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_content},
        ],
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    if not image_data_urls:
        payload["response_format"] = {"type": "json_object"}
    try:
        response = requests.post(
            f"{settings.DEEPSEEK_BASE_URL}/chat/completions",
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
            json=payload,
            timeout=settings.RESEARCH_LLM_TIMEOUT,
        )
    except requests.RequestException as exc:
        latency_ms = int((time.perf_counter() - started) * 1000)
        ApiUsage.objects.create(
            provider="deepseek",
            model=model,
            operation=operation,
            run=run,
            latency_ms=latency_ms,
            success=False,
            error_type="network_error",
        )
        raise AIServiceUnavailable("模型网络请求失败。") from exc

    latency_ms = int((time.perf_counter() - started) * 1000)
    if response.status_code >= 400:
        error_type = "http_error"
        try:
            error_type = (response.json().get("error") or {}).get("type") or error_type
        except Exception:
            pass
        ApiUsage.objects.create(
            provider="deepseek",
            model=model,
            operation=operation,
            run=run,
            latency_ms=latency_ms,
            success=False,
            error_type=error_type[:80],
        )
        raise AIServiceUnavailable(f"模型接口返回 HTTP {response.status_code}。")

    payload_json = response.json()
    usage = payload_json.get("usage") or {}
    prompt_tokens = int(usage.get("prompt_tokens") or 0)
    completion_tokens = int(usage.get("completion_tokens") or 0)
    input_rate = Decimal(str(getattr(settings, "DEEPSEEK_INPUT_COST_PER_M", 0)))
    output_rate = Decimal(str(getattr(settings, "DEEPSEEK_OUTPUT_COST_PER_M", 0)))
    estimated_cost = (
        Decimal(prompt_tokens) * input_rate + Decimal(completion_tokens) * output_rate
    ) / Decimal("1000000")
    choices = payload_json.get("choices") or []
    choice = choices[0] if choices else {}
    finish_reason = choice.get("finish_reason") or ""
    content = ((choice.get("message") or {}).get("content") or "").strip()
    parse_error_type = ""
    try:
        if finish_reason == "length":
            parse_error_type = "length_limit"
            raise AIResponseError("模型输出达到长度上限。")
        data = _extract_json(content)
    except AIResponseError as exc:
        parse_error_type = parse_error_type or "json_parse_error"
        logger.warning(
            "DeepSeek response unusable for operation=%s finish_reason=%s chars=%s error=%s",
            operation,
            finish_reason,
            len(content),
            exc,
        )
        ApiUsage.objects.create(
            provider="deepseek",
            model=model,
            operation=operation,
            run=run,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            cached_tokens=int((usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0),
            estimated_cost=estimated_cost,
            latency_ms=latency_ms,
            success=False,
            error_type=parse_error_type,
        )
        raise
    ApiUsage.objects.create(
        provider="deepseek",
        model=model,
        operation=operation,
        run=run,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        cached_tokens=int((usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0),
        estimated_cost=estimated_cost,
        latency_ms=latency_ms,
        success=True,
    )
    return AIJSONResult(
        data=data,
        model=model,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        latency_ms=latency_ms,
        estimated_cost=estimated_cost,
    )
