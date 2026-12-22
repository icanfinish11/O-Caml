from __future__ import annotations

import logging
import re

import requests
from django.conf import settings

from workbench.models import Project


logger = logging.getLogger(__name__)


def _github_headers() -> dict[str, str]:
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "O-CamlResearch/0.1",
    }
    if settings.GITHUB_TOKEN:
        headers["Authorization"] = f"Bearer {settings.GITHUB_TOKEN}"
    return headers


def discover_project_urls(input_text: str, category: str, depth: str) -> tuple[list[str], str]:
    """Discover public repository candidates without paid search infrastructure."""
    if category not in {Project.Category.SOFTWARE, Project.Category.AI_APPLICATION}:
        return [], "该类别尚无免密钥通用搜索适配器"
    query = re.sub(r"https?://\S+", " ", input_text)
    query = re.sub(r"[，。；：！？,.!?\n\r]+", " ", query)
    query = re.sub(r"\s+", " ", query).strip()[:180]
    if len(query) < 3:
        return [], "输入中没有足够的检索词"
    limit = {"fast": 2, "standard": 3, "deep": 4}.get(depth, 3)
    try:
        response = requests.get(
            "https://api.github.com/search/repositories",
            headers=_github_headers(),
            params={"q": query, "sort": "stars", "order": "desc", "per_page": limit},
            timeout=settings.RESEARCH_FETCH_TIMEOUT,
        )
        if response.status_code == 403:
            return [], "GitHub 搜索配额暂时不可用"
        response.raise_for_status()
        items = response.json().get("items") or []
        urls = [item.get("html_url") for item in items if item.get("html_url")][:limit]
        if not urls:
            return [], "GitHub 搜索未返回匹配仓库"
        return urls, ""
    except requests.RequestException:
        logger.warning("GitHub discovery failed", exc_info=True)
        return [], "GitHub 搜索请求失败"
