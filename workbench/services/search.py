from __future__ import annotations

import logging
import re
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

import requests
from django.conf import settings
from ddgs import DDGS

from workbench.models import Project


logger = logging.getLogger(__name__)
CJK_RE = re.compile(r"[\u4e00-\u9fff]")
TRACKING_KEYS = {
    "utm_source",
    "utm_medium",
    "utm_campaign",
    "utm_term",
    "utm_content",
    "spm_id_from",
    "vd_source",
    "share_source",
    "share_medium",
    "gclid",
    "fbclid",
}
BLOCKED_HOSTS = {
    "facebook.com",
    "instagram.com",
    "pinterest.com",
    "tiktok.com",
}
GENERIC_TERMS = {
    "ai",
    "app",
    "tool",
    "software",
    "project",
    "product",
    "idea",
    "the",
    "and",
    "for",
    "一个",
    "面向",
    "独立",
    "开发",
    "发者",
    "工具",
    "软件",
    "项目",
    "产品",
    "成本",
    "经验",
    "official",
    "documentation",
    "docs",
    "tutorial",
    "failure",
    "failed",
    "limitations",
    "limitation",
    "risks",
    "risk",
    "pricing",
    "alternatives",
    "github",
    "issue",
    "public",
    "data",
    "case",
    "study",
    "studies",
    "tutorial",
    "official",
    "open",
    "source",
    "indie",
    "developer",
    "developers",
    "tech",
    "stack",
    "terms",
}


@dataclass
class SearchCandidate:
    url: str
    title: str
    snippet: str
    provider: str
    query: str
    rank: int
    score: int = 0

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class SearchDiscovery:
    queries: list[str]
    candidates: list[SearchCandidate]
    stats: dict


def _github_headers() -> dict[str, str]:
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "O-CamlResearch/0.1",
    }
    if settings.GITHUB_TOKEN:
        headers["Authorization"] = f"Bearer {settings.GITHUB_TOKEN}"
    return headers


def canonical_url(url: str) -> str:
    parsed = urlparse(url.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return ""
    host = parsed.hostname.lower().removeprefix("www.")
    netloc = host if not parsed.port else f"{host}:{parsed.port}"
    query = urlencode(
        [(key, value) for key, value in parse_qsl(parsed.query, keep_blank_values=True) if key.lower() not in TRACKING_KEYS]
    )
    path = parsed.path.rstrip("/") or "/"
    return urlunparse((parsed.scheme, netloc, path, "", query, ""))


def _host(url: str) -> str:
    return (urlparse(url).hostname or "").lower()


def clean_topic(value: str, limit: int = 72) -> str:
    raw = re.sub(r"https?://\S+", " ", value or "")
    clauses = [item.strip() for item in re.split(r"[，。；：！？、,.!?\n\r]+", raw) if item.strip()]
    phrases = [
        "我想制作一个",
        "我想做一个",
        "想制作一个",
        "想做一个",
        "我想制作",
        "我想做",
        "做一个",
        "想做出",
        "帮我分析",
        "帮我看看",
        "请问",
        "如何",
        "怎么做",
    ]
    selected = ""
    for clause in clauses:
        cleaned = clause
        for phrase in phrases:
            cleaned = cleaned.replace(phrase, " ")
        cleaned = re.sub(r"\s+", " ", cleaned).strip(" -—·:：")
        if len(cleaned) >= 4:
            selected = cleaned
            break
    if not selected and clauses:
        selected = clauses[0]
    return selected[:limit].strip()


def _relevance_terms(topic: str) -> set[str]:
    terms = {
        token.lower()
        for token in re.findall(r"[A-Za-z][A-Za-z0-9.+#-]{1,}", topic)
        if token.lower() not in GENERIC_TERMS
    }
    for run in re.findall(r"[\u4e00-\u9fff]{2,}", topic):
        for index in range(len(run) - 1):
            bigram = run[index:index + 2]
            if bigram not in GENERIC_TERMS:
                terms.add(bigram)
    return terms


def _matches_topic(text: str, terms: set[str], min_hits: int = 1) -> bool:
    if not terms:
        return True
    lowered = (text or "").lower()
    return sum(1 for term in terms if term in lowered) >= min_hits


def _github_keywords(query: str) -> str:
    tokens = re.findall(r"[A-Za-z][A-Za-z0-9.+#-]{1,}", query or "")
    selected = []
    seen = set()
    for token in tokens:
        normalized = token.lower().strip(".+#-")
        if len(normalized) < 2 or normalized in GENERIC_TERMS or normalized in seen:
            continue
        seen.add(normalized)
        selected.append(normalized)
        if len(selected) >= 4:
            break
    return " ".join(selected)


def build_search_queries(
    input_text: str,
    category: str,
    depth: str,
    seed_titles: list[str] | None = None,
    extra_queries: list[str] | None = None,
) -> list[str]:
    primary = clean_topic(input_text)
    seed = clean_topic((seed_titles or [""])[0], 56)
    if len(primary) < 4:
        primary = seed
    if not primary:
        return []
    suffix = {
        Project.Category.DIGITAL_CONTENT: "制作 成本 技术 经验",
        Project.Category.SOFTWARE: "开源 GitHub 技术 成本",
        Project.Category.AI_APPLICATION: "开源 实现 成本 限制 经验",
        Project.Category.CREATOR_GOODS: "3D打印 成本 定价 销售 经验",
        Project.Category.GENERAL: "真实案例 成本 经验",
    }.get(category, "真实案例 成本 经验")
    queries: list[str] = [
        f'"{primary}" {suffix}',
        f'"{primary}" 失败 踩坑 复盘 争议',
        f'"{primary}" 官方文档 教程 数据',
        f'"{primary}" 实测 评测 对比',
        f'"{primary}" tutorial failure case study cost',
        f'"{primary}" limitations issue GitHub',
        f'"{primary}" pricing alternatives open source',
    ]
    if seed and seed.lower() != primary.lower():
        queries.insert(3, f'"{seed}" 制作 技术 分析 经验')
        queries.insert(5, f'"{seed}" 争议 失败 评测 cost tutorial')
    limit = {"fast": 3, "standard": 5, "deep": 7}.get(depth, 5)
    unique: list[str] = []
    seen: set[str] = set()
    for query in queries:
        normalized = query.lower().strip()
        if normalized in seen:
            continue
        seen.add(normalized)
        unique.append(query)
    ai_unique: list[str] = []
    for query in extra_queries or []:
        value = str(query or "").strip()[:180]
        normalized = value.lower()
        if len(value) < 4 or normalized in seen:
            continue
        seen.add(normalized)
        ai_unique.append(value)
        if len(ai_unique) >= max(1, limit // 2):
            break
    deterministic = unique[: max(1, limit - len(ai_unique))]
    return (deterministic + ai_unique)[:limit]


def _score_candidate(url: str, category: str, rank: int) -> int:
    host = _host(url)
    score = max(0, 25 - rank * 3)
    if host.startswith(("docs.", "developer.", "developers.", "help.", "platform.", "learn.")):
        score += 100
    if host in {
        "docs.djangoproject.com",
        "docs.python.org",
        "developer.mozilla.org",
        "docs.github.com",
        "platform.openai.com",
        "docs.anthropic.com",
        "api-docs.deepseek.com",
        "developers.google.com",
        "developer.apple.com",
        "learn.microsoft.com",
    }:
        score += 110
    path = urlparse(url).path.lower()
    if host == "github.com" and "/issues/" in path:
        score += 88
    elif host == "github.com" and "/discussions/" in path:
        score += 82
    elif host == "github.com":
        score += 76
    if category == Project.Category.DIGITAL_CONTENT and host.endswith(("bilibili.com", "youtube.com", "youtu.be")):
        score += 72
    if host in {"news.ycombinator.com", "reddit.com", "stackoverflow.com", "v2ex.com", "zhihu.com", "medium.com", "dev.to"} or host.endswith(".reddit.com"):
        score += 42
    if host.endswith((".gov", ".edu")):
        score += 85
    return score


def _dedupe_candidates(candidates: list[SearchCandidate], category: str, limit: int) -> list[SearchCandidate]:
    deduped: dict[str, SearchCandidate] = {}
    for candidate in candidates:
        canonical = canonical_url(candidate.url)
        if not canonical:
            continue
        host = _host(canonical)
        if any(host == blocked or host.endswith(f".{blocked}") for blocked in BLOCKED_HOSTS):
            continue
        candidate.url = canonical
        candidate.score = _score_candidate(canonical, category, candidate.rank)
        existing = deduped.get(canonical)
        if existing is None or candidate.score > existing.score:
            deduped[canonical] = candidate
    ordered = sorted(deduped.values(), key=lambda item: item.score, reverse=True)
    selected: list[SearchCandidate] = []
    per_host: dict[str, int] = {}
    for candidate in ordered:
        host = _host(candidate.url)
        if per_host.get(host, 0) >= 2:
            continue
        selected.append(candidate)
        per_host[host] = per_host.get(host, 0) + 1
        if len(selected) >= limit:
            break
    return selected


def _ddgs_search(query: str, max_results: int) -> list[SearchCandidate]:
    kwargs = {"max_results": max_results}
    if CJK_RE.search(query):
        kwargs["region"] = "cn-zh"
    try:
        rows = DDGS().text(query, **kwargs)
    except Exception as exc:
        logger.warning("DDGS search failed: %s", type(exc).__name__)
        return []
    candidates = []
    for rank, row in enumerate(rows[:max_results]):
        href = str(row.get("href") or "").strip()
        if not href:
            continue
        candidates.append(
            SearchCandidate(
                url=href,
                title=str(row.get("title") or href)[:240],
                snippet=str(row.get("body") or "")[:700],
                provider="ddgs",
                query=query,
                rank=rank,
            )
        )
    return candidates


def _bing_rss_search(query: str, max_results: int) -> list[SearchCandidate]:
    quoted = re.search(r'"([^"]+)"', query)
    focus = quoted.group(1) if quoted else query
    relevance_terms = _relevance_terms(focus)
    try:
        response = requests.get(
            "https://www.bing.com/search",
            params={"q": query.replace('"', ""), "format": "rss"},
            headers={"User-Agent": "Mozilla/5.0 O-CamlResearch/0.1"},
            timeout=settings.RESEARCH_FETCH_TIMEOUT,
        )
        response.raise_for_status()
        root = ET.fromstring(response.content)
        items = root.findall(".//item")
    except (requests.RequestException, ET.ParseError):
        logger.warning("Bing RSS discovery failed", exc_info=True)
        return []
    candidates = []
    min_hits = 2 if len(relevance_terms) >= 2 else 1
    relevant_items = [
        item
        for item in items
        if _matches_topic(
            f"{item.findtext('title') or ''} {item.findtext('description') or ''}",
            relevance_terms,
            min_hits=min_hits,
        )
    ]
    for rank, item in enumerate(relevant_items[:max_results]):
        href = (item.findtext("link") or "").strip()
        if not href:
            continue
        candidates.append(
            SearchCandidate(
                url=href,
                title=(item.findtext("title") or href)[:240],
                snippet=(item.findtext("description") or "")[:700],
                provider="bing_rss",
                query=query,
                rank=rank,
            )
        )
    return candidates


def _github_repo_search(query: str, limit: int) -> list[SearchCandidate]:
    try:
        response = requests.get(
            "https://api.github.com/search/repositories",
            headers=_github_headers(),
            params={"q": query, "sort": "stars", "order": "desc", "per_page": limit},
            timeout=settings.RESEARCH_FETCH_TIMEOUT,
        )
        if response.status_code == 403:
            return []
        response.raise_for_status()
        items = response.json().get("items") or []
        return [
            SearchCandidate(
                url=item.get("html_url") or "",
                title=item.get("full_name") or "GitHub repository",
                snippet=(item.get("description") or "")[:700],
                provider="github_repo",
                query=query,
                rank=rank,
            )
            for rank, item in enumerate(items[:limit])
            if item.get("html_url")
        ]
    except requests.RequestException:
        logger.warning("GitHub repository discovery failed", exc_info=True)
        return []


def _github_issue_search(topic: str, limit: int) -> list[SearchCandidate]:
    terms = _relevance_terms(topic)
    try:
        response = requests.get(
            "https://api.github.com/search/issues",
            headers=_github_headers(),
            params={"q": f"{topic} bug OR failed OR limitation type:issue", "per_page": limit * 3},
            timeout=settings.RESEARCH_FETCH_TIMEOUT,
        )
        if response.status_code == 403:
            return []
        response.raise_for_status()
        items = response.json().get("items") or []
        relevant = [
            item
            for item in items
            if "pull_request" not in item
            and _matches_topic(item.get("title") or "", terms)
        ]
        return [
            SearchCandidate(
                url=item.get("html_url") or "",
                title=item.get("title") or "GitHub issue",
                snippet=(item.get("body") or "")[:700],
                provider="github_issue",
                query=topic,
                rank=rank,
            )
            for rank, item in enumerate(relevant[:limit])
            if item.get("html_url") and "pull_request" not in item
        ]
    except requests.RequestException:
        logger.warning("GitHub issue discovery failed", exc_info=True)
        return []


def discover_search_candidates(
    input_text: str,
    category: str,
    depth: str,
    seed_titles: list[str] | None = None,
    existing_urls: list[str] | None = None,
    extra_queries: list[str] | None = None,
) -> SearchDiscovery:
    queries = build_search_queries(input_text, category, depth, seed_titles, extra_queries)
    if not queries:
        return SearchDiscovery([], [], {"providers": {}, "raw_candidates": 0, "selected_candidates": 0})
    per_query = {"fast": 2, "standard": 3, "deep": 4}.get(depth, 3)
    candidate_limit = {"fast": 6, "standard": 10, "deep": 14}.get(depth, 10)
    raw: list[SearchCandidate] = []
    provider_counts: dict[str, int] = {}
    ddgs_empty_streak = 0
    for query in queries:
        rows = []
        if ddgs_empty_streak < 2:
            rows = _ddgs_search(query, per_query)
            ddgs_empty_streak = 0 if rows else ddgs_empty_streak + 1
        raw.extend(rows)
        provider_counts["ddgs"] = provider_counts.get("ddgs", 0) + len(rows)
        if not rows:
            rows = _bing_rss_search(query, per_query)
            raw.extend(rows)
            provider_counts["bing_rss"] = provider_counts.get("bing_rss", 0) + len(rows)
    topic = clean_topic(input_text) or clean_topic((seed_titles or [""])[0], 60)
    github_query = ""
    for extra_query in extra_queries or []:
        candidate = _github_keywords(extra_query)
        if len(candidate.split()) >= 2:
            github_query = candidate
            break
    if not github_query and topic and category in {Project.Category.SOFTWARE, Project.Category.AI_APPLICATION}:
        github_query = _github_keywords(topic) or topic
    if github_query:
        repo_limit = {"fast": 2, "standard": 3, "deep": 4}.get(depth, 3)
        issue_limit = {"fast": 1, "standard": 2, "deep": 3}.get(depth, 2)
        repos = _github_repo_search(github_query, repo_limit)
        issues = _github_issue_search(github_query, issue_limit) if len(github_query.split()) >= 3 else []
        raw.extend(repos)
        raw.extend(issues)
        provider_counts["github_repo"] = provider_counts.get("github_repo", 0) + len(repos)
        provider_counts["github_issue"] = provider_counts.get("github_issue", 0) + len(issues)
    excluded = {canonical_url(url) for url in (existing_urls or [])}
    filtered = [item for item in raw if canonical_url(item.url) not in excluded and canonical_url(item.url)]
    selected = _dedupe_candidates(filtered, category, candidate_limit)
    stats = {
        "queries": queries,
        "providers": provider_counts,
        "github_query": github_query,
        "raw_candidates": len(raw),
        "selected_candidates": len(selected),
    }
    return SearchDiscovery(queries, selected, stats)


def discover_project_urls(input_text: str, category: str, depth: str) -> tuple[list[str], str]:
    """Backward-compatible repository-only discovery helper."""
    if category not in {Project.Category.SOFTWARE, Project.Category.AI_APPLICATION}:
        return [], "该类别需要通用搜索适配器"
    query = clean_topic(input_text, 180)
    if len(query) < 3:
        return [], "输入中没有足够的检索词"
    limit = {"fast": 2, "standard": 3, "deep": 4}.get(depth, 3)
    repos = _github_repo_search(query, limit)
    if not repos:
        return [], "GitHub 搜索未返回匹配仓库或配额不可用"
    return [item.url for item in repos], ""
