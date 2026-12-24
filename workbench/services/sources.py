from __future__ import annotations

import base64
import hashlib
import ipaddress
import json
import logging
import re
import socket
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone as dt_timezone
from typing import Callable
from urllib.parse import parse_qs, urljoin, urlparse

import requests
from bs4 import BeautifulSoup
from charset_normalizer import from_bytes
from django.conf import settings

from .video import VideoContentUnavailable, VideoExtraction, extract_video_content_url, is_video_url


USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36 O-CamlResearch/0.1"
)
logger = logging.getLogger(__name__)
URL_RE = re.compile(r"https?://[^\s<>\"'，。；：！？）】》]+")


@dataclass
class SourceDocument:
    title: str
    url: str
    source_type: str
    publisher: str
    tier: int
    excerpt: str
    locator: str
    independence_key: str
    is_direct: bool
    metadata: dict
    visual_frames: list[dict] = field(default_factory=list, repr=False, compare=False)

    @property
    def content_hash(self) -> str:
        payload = f"{self.url}\n{self.title}\n{self.excerpt}".encode("utf-8")
        return hashlib.sha256(payload).hexdigest()

    def as_evidence_kwargs(self) -> dict:
        data = asdict(self)
        data.pop("visual_frames", None)
        data["content_hash"] = self.content_hash
        return data


class SourceError(RuntimeError):
    pass


def assert_public_url(url: str) -> None:
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise SourceError("只允许读取公开的 HTTP/HTTPS 地址。")
    host = parsed.hostname.rstrip(".").lower()
    if host in {"localhost", "localhost.localdomain"} or host.endswith(".local"):
        raise SourceError("不允许读取本机或局域网地址。")
    try:
        infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80), type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise SourceError("无法解析目标主机。") from exc
    addresses = {info[4][0] for info in infos}
    if not addresses:
        raise SourceError("目标主机没有可用地址。")
    for raw_address in addresses:
        address = ipaddress.ip_address(raw_address.split("%", 1)[0])
        if settings.ALLOW_PROXY_FAKE_IP_DNS and address in ipaddress.ip_network("198.18.0.0/15"):
            continue
        if not address.is_global:
            raise SourceError("不允许读取私网、回环、链路本地或保留网段。")


def extract_urls(text: str) -> list[str]:
    found: list[str] = []
    for raw in URL_RE.findall(text or ""):
        cleaned = raw.rstrip(".,;:!?)]}，。；：！？）】》")
        if cleaned not in found:
            found.append(cleaned)
    return found


def _clean_text(value: str, limit: int = 4000) -> str:
    value = re.sub(r"\s+", " ", value or "").strip()
    return value[:limit]


def _seconds(started: float) -> int:
    return int((datetime.now(dt_timezone.utc).timestamp() - started) * 1000)


def _request(session: requests.Session, url: str, **kwargs) -> requests.Response:
    kwargs.setdefault("timeout", settings.RESEARCH_FETCH_TIMEOUT)
    headers = dict(kwargs.pop("headers", {}))
    headers.setdefault("User-Agent", USER_AGENT)
    response = session.get(url, headers=headers, **kwargs)
    response.raise_for_status()
    return response


def _github_headers() -> dict[str, str]:
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if settings.GITHUB_TOKEN:
        headers["Authorization"] = f"Bearer {settings.GITHUB_TOKEN}"
    return headers


def _github_repo(url: str, session: requests.Session) -> SourceDocument:
    parsed = urlparse(url)
    parts = [part for part in parsed.path.split("/") if part]
    if len(parts) < 2:
        raise SourceError("GitHub 链接缺少 owner/repo。")
    owner, repo = parts[0], parts[1].removesuffix(".git")
    api = f"https://api.github.com/repos/{owner}/{repo}"
    headers = _github_headers()
    repo_data = _request(session, api, headers=headers).json()

    readme_excerpt = ""
    try:
        readme_payload = _request(session, f"{api}/readme", headers=headers).json()
        readme_excerpt = base64.b64decode(readme_payload.get("content", "")).decode("utf-8", errors="replace")
        readme_excerpt = BeautifulSoup(readme_excerpt, "html.parser").get_text(" ", strip=True)
    except Exception:
        readme_excerpt = ""

    release_text = ""
    try:
        release = _request(session, f"{api}/releases/latest", headers=headers).json()
        release_text = f"最新发布：{release.get('tag_name') or release.get('name') or '未命名'}，发布时间 {release.get('published_at') or '未知'}。"
    except Exception:
        release_text = "未读取到正式 Release。"

    issues_text = ""
    try:
        issues = _request(
            session,
            f"{api}/issues",
            headers=headers,
            params={"state": "all", "per_page": 5, "sort": "comments", "direction": "desc"},
        ).json()
        issue_lines = []
        for issue in issues:
            if "pull_request" in issue:
                continue
            issue_lines.append(
                f"#{issue.get('number')} {issue.get('title')} [{issue.get('state')}，评论 {issue.get('comments', 0)}]"
            )
        issues_text = "；".join(issue_lines[:4])
    except Exception:
        issues_text = "未读取到 issue 样本。"

    license_data = repo_data.get("license") or {}
    license_name = license_data.get("spdx_id") or license_data.get("name") or "未声明"
    excerpt = (
        f"GitHub 仓库 {repo_data.get('full_name')}: {repo_data.get('description') or '无简介'}。"
        f" stars={repo_data.get('stargazers_count', 0)}，forks={repo_data.get('forks_count', 0)}，"
        f"open_issues={repo_data.get('open_issues_count', 0)}，license={license_name}，"
        f"默认分支={repo_data.get('default_branch') or '未知'}，最近推送={repo_data.get('pushed_at') or '未知'}。"
        f" {release_text} Issue 样本：{issues_text or '无'}。"
        f" README 摘录：{_clean_text(readme_excerpt, 1800)}"
    )
    return SourceDocument(
        title=repo_data.get("full_name") or f"{owner}/{repo}",
        url=repo_data.get("html_url") or url,
        source_type="github",
        publisher="GitHub",
        tier=1,
        excerpt=_clean_text(excerpt, 3600),
        locator=f"repository={owner}/{repo}",
        independence_key=f"github:{owner.lower()}/{repo.lower()}",
        is_direct=True,
        metadata={
            "stars": repo_data.get("stargazers_count", 0),
            "forks": repo_data.get("forks_count", 0),
            "open_issues": repo_data.get("open_issues_count", 0),
            "license": license_name,
            "pushed_at": repo_data.get("pushed_at"),
            "archived": bool(repo_data.get("archived")),
            "default_branch": repo_data.get("default_branch"),
            "description": repo_data.get("description") or "",
        },
    )


def _github_issue(url: str, session: requests.Session) -> SourceDocument:
    parsed = urlparse(url)
    parts = [part for part in parsed.path.split("/") if part]
    if len(parts) < 4 or parts[2] != "issues" or not parts[3].isdigit():
        raise SourceError("GitHub issue 链接格式不正确。")
    owner, repo, number = parts[0], parts[1], parts[3]
    api = f"https://api.github.com/repos/{owner}/{repo}/issues/{number}"
    headers = _github_headers()
    issue = _request(session, api, headers=headers).json()
    comments_text = ""
    try:
        comments = _request(
            session,
            f"{api}/comments",
            headers=headers,
            params={"per_page": 5},
        ).json()
        lines = [
            f"{item.get('user', {}).get('login', '用户')}：{_clean_text(item.get('body', ''), 260)}"
            for item in comments[:5]
        ]
        comments_text = " | ".join(lines)
    except Exception:
        comments_text = ""
    excerpt = (
        f"GitHub Issue {owner}/{repo}#{number}：{issue.get('title') or '无标题'}。"
        f" 状态：{issue.get('state') or '未知'}；创建：{issue.get('created_at') or '未知'}；"
        f" 更新：{issue.get('updated_at') or '未知'}；评论：{issue.get('comments', 0)}。"
        f" 正文摘录：{_clean_text(issue.get('body') or '', 1800)}"
        f" 评论摘录：{comments_text or '无'}"
    )
    return SourceDocument(
        title=f"{owner}/{repo}#{number} · {issue.get('title') or 'Issue'}",
        url=issue.get("html_url") or url,
        source_type="github_issue",
        publisher="GitHub Issue",
        tier=2,
        excerpt=_clean_text(excerpt, 3600),
        locator=f"issue={owner}/{repo}#{number}",
        independence_key=f"github-issue:{owner.lower()}/{repo.lower()}#{number}",
        is_direct=True,
        metadata={
            "owner": owner,
            "repo": repo,
            "number": int(number),
            "state": issue.get("state"),
            "comments": issue.get("comments", 0),
        },
    )


def _bilibili_video(url: str, session: requests.Session) -> SourceDocument:
    match = re.search(r"(BV[0-9A-Za-z]{10})", url)
    if not match:
        raise SourceError("Bilibili 链接中未找到 BV 号。")
    bvid = match.group(1)
    headers = {"Referer": "https://www.bilibili.com/"}
    payload = _request(
        session,
        "https://api.bilibili.com/x/web-interface/view",
        headers=headers,
        params={"bvid": bvid},
    ).json()
    if payload.get("code") != 0:
        raise SourceError(f"Bilibili 返回错误：{payload.get('message', '未知错误')}")
    video = payload["data"]
    stats = video.get("stat") or {}

    tags: list[str] = []
    try:
        tags_payload = _request(
            session,
            "https://api.bilibili.com/x/tag/archive/tags",
            headers=headers,
            params={"bvid": bvid},
        ).json()
        tags = [tag.get("tag_name", "") for tag in (tags_payload.get("data") or []) if tag.get("tag_name")]
    except Exception:
        tags = []

    replies: list[str] = []
    try:
        reply_payload = _request(
            session,
            "https://api.bilibili.com/x/v2/reply/main",
            headers=headers,
            params={"next": 0, "type": 1, "oid": video.get("aid"), "mode": 3},
        ).json()
        top = ((reply_payload.get("data") or {}).get("replies") or [])[:6]
        replies = [
            f"{item.get('member', {}).get('uname', '用户')}：{_clean_text(item.get('content', {}).get('message', ''), 160)}"
            for item in top
        ]
    except Exception:
        replies = []

    desc = _clean_text(video.get("desc", ""), 1000)
    tags_text = "、".join(tags[:10]) if tags else "无"
    comment_text = " | ".join(replies) if replies else "未读取到公开热评"
    excerpt = (
        f"Bilibili 视频《{video.get('title')}》，作者 {((video.get('owner') or {}).get('name') or '未知')}，"
        f"时长 {video.get('duration', 0)} 秒，发布于 {video.get('pubdate')}。"
        f" 播放 {stats.get('view', 0)}，点赞 {stats.get('like', 0)}，投币 {stats.get('coin', 0)}，"
        f"收藏 {stats.get('favorite', 0)}，评论 {stats.get('reply', 0)}。标签：{tags_text}。"
        f" 简介摘录：{desc or '无'}。公开热评（仅为弱证据）：{comment_text}"
    )


def document_from_video_extraction(
    extraction: VideoExtraction,
    *,
    source_url: str = "",
    independence_key: str | None = None,
) -> SourceDocument:
    url = source_url or extraction.source_url
    host = (urlparse(url).hostname or "").lower().removeprefix("www.") if url else "upload"
    key = independence_key or f"video-content:{host}:{hashlib.sha1(url.encode('utf-8')).hexdigest()[:16]}"
    return SourceDocument(
        title=extraction.title,
        url=url,
        source_type="video_content",
        publisher=extraction.publisher or host,
        tier=2,
        excerpt=extraction.build_excerpt(),
        locator=f"video-content;method={extraction.method};duration={extraction.duration:.1f}s",
        independence_key=key,
        is_direct=True,
        visual_frames=extraction.visual_frames,
        metadata={
            "duration": extraction.duration,
            "method": extraction.method,
            "language": extraction.language,
            "language_probability": extraction.language_probability,
            "transcript_chars": extraction.transcript_chars,
            "ocr_unique_chars": extraction.ocr_unique_chars,
            "transcript_coverage": extraction.transcript_coverage,
            "transcript_attempted": extraction.transcript_attempted,
            "ocr_attempted": extraction.ocr_attempted,
            "visual_analysis": extraction.visual_analysis,
            "visual_metrics": extraction.visual_metrics,
            "attempts": extraction.attempts,
            "content_ready": True,
            "uploaded": not bool(url),
            "original_name": extraction.original_name,
        },
    )
    return SourceDocument(
        title=video.get("title") or f"Bilibili {bvid}",
        url=f"https://www.bilibili.com/video/{bvid}",
        source_type="bilibili",
        publisher="Bilibili",
        tier=3,
        excerpt=_clean_text(excerpt, 3600),
        locator=f"bvid={bvid}",
        independence_key=f"bilibili:{bvid}",
        is_direct=False,
        metadata={
            "bvid": bvid,
            "author": (video.get("owner") or {}).get("name"),
            "duration": video.get("duration"),
            "tags": tags,
            "stats": {
                key: stats.get(key, 0)
                for key in ["view", "like", "coin", "favorite", "reply", "share"]
            },
            "has_subtitle": bool((video.get("subtitle") or {}).get("list")),
        },
    )


def _youtube_video(url: str, session: requests.Session) -> SourceDocument:
    parsed = urlparse(url)
    video_id = None
    if parsed.hostname and "youtu.be" in parsed.hostname:
        video_id = parsed.path.strip("/")
    elif parsed.query:
        video_id = parse_qs(parsed.query).get("v", [None])[0]
    if not video_id:
        raise SourceError("YouTube 链接中未找到视频 ID。")

    if settings.YOUTUBE_API_KEY:
        data = _request(
            session,
            "https://www.googleapis.com/youtube/v3/videos",
            params={"part": "snippet,statistics,contentDetails", "id": video_id, "key": settings.YOUTUBE_API_KEY},
        ).json()
        item = (data.get("items") or [None])[0]
        if not item:
            raise SourceError("YouTube API 未返回视频。")
        snippet = item.get("snippet") or {}
        stats = item.get("statistics") or {}
        excerpt = (
            f"YouTube 视频《{snippet.get('title')}》，频道 {snippet.get('channelTitle')}，发布于 {snippet.get('publishedAt')}。"
            f" 播放 {stats.get('viewCount', '未知')}，点赞 {stats.get('likeCount', '未知')}，评论 {stats.get('commentCount', '未知')}。"
            f" 简介摘录：{_clean_text(snippet.get('description', ''), 1600)}"
        )
        metadata = {"video_id": video_id, "channel": snippet.get("channelTitle"), "stats": stats}
        resolved_title = snippet.get("title") or video_id
    else:
        oembed = _request(
            session,
            "https://www.youtube.com/oembed",
            params={"url": url, "format": "json"},
        ).json()
        excerpt = (
            f"YouTube 视频《{oembed.get('title')}》，频道 {oembed.get('author_name')}。"
            " 未配置 YouTube API Key，只能读取 oEmbed 标题与作者，不能核验播放、评论或简介。"
        )
        metadata = {"video_id": video_id, "channel": oembed.get("author_name"), "degraded": True}
        resolved_title = oembed.get("title") or video_id

    return SourceDocument(
        title=resolved_title,
        url=f"https://www.youtube.com/watch?v={video_id}",
        source_type="youtube",
        publisher="YouTube",
        tier=3,
        excerpt=_clean_text(excerpt, 3600),
        locator=f"video_id={video_id}",
        independence_key=f"youtube:{video_id}",
        is_direct=False,
        metadata=metadata,
    )


def _article(url: str, session: requests.Session) -> SourceDocument:
    current = url
    response = None
    for _ in range(4):
        assert_public_url(current)
        response = _request(session, current, allow_redirects=False, stream=True)
        if response.status_code not in {301, 302, 303, 307, 308}:
            break
        location = response.headers.get("location")
        if not location:
            break
        current = urljoin(current, location)
    else:
        raise SourceError("网页重定向次数过多。")
    if response is None:
        raise SourceError("网页读取失败。")
    content_type = response.headers.get("content-type", "")
    if "html" not in content_type and "text" not in content_type:
        raise SourceError("该链接不是可读取的网页文本。")
    chunks = []
    total = 0
    for chunk in response.iter_content(chunk_size=32768):
        chunks.append(chunk)
        total += len(chunk)
        if total > 2_000_000:
            break
    body = b"".join(chunks)
    encoding = response.encoding
    if not encoding or encoding.lower() == "iso-8859-1":
        detected = from_bytes(body[:200_000]).best()
        encoding = detected.encoding if detected else "utf-8"
    raw = body.decode(encoding, errors="replace")
    soup = BeautifulSoup(raw, "html.parser")
    for node in soup(["script", "style", "noscript", "svg", "nav", "footer", "header", "aside", "form"]):
        node.decompose()
    title = _clean_text((soup.title.string if soup.title and soup.title.string else ""), 220)
    h1 = soup.find("h1")
    if h1:
        title = _clean_text(h1.get_text(" ", strip=True), 220) or title
    body_text = _clean_text(soup.get_text(" ", strip=True), 3400)
    if len(body_text) < 160:
        raise SourceError("网页正文过短，无法作为研究材料。")
    final_url = response.url or url
    host = (urlparse(final_url).hostname or "web").lower()
    normalized_host = host.removeprefix("www.")
    official = (
        normalized_host in {
            "docs.djangoproject.com",
            "docs.python.org",
            "developer.mozilla.org",
            "docs.github.com",
            "docs.docker.com",
            "docs.aws.amazon.com",
            "docs.oracle.com",
            "docs.nvidia.com",
            "docs.unity3d.com",
            "docs.blender.org",
            "docs.flutter.dev",
            "docs.pytorch.org",
            "help.aliyun.com",
            "docs.aliyun.com",
            "cloud.google.com",
            "platform.openai.com",
            "docs.anthropic.com",
            "api-docs.deepseek.com",
            "developers.google.com",
            "developer.apple.com",
            "learn.microsoft.com",
        }
        or normalized_host.endswith((".gov", ".edu"))
    )
    community = normalized_host in {
        "reddit.com",
        "news.ycombinator.com",
        "stackoverflow.com",
        "v2ex.com",
        "zhihu.com",
        "medium.com",
        "dev.to",
    } or normalized_host.endswith(".reddit.com")
    source_type = "official_docs" if official else "forum" if community else "article"
    return SourceDocument(
        title=title or host,
        url=final_url,
        source_type=source_type,
        publisher=normalized_host,
        tier=1 if official else 3,
        excerpt=_clean_text(body_text, 3600),
        locator="body-text",
        independence_key=f"web:{normalized_host}",
        is_direct=official,
        metadata={
            "status_code": response.status_code,
            "content_type": content_type,
            "evidence_scope": "specification" if official else "experience_or_secondary",
        },
    )


def ingest_url(
    url: str,
    session: requests.Session | None = None,
    extract_video: bool = True,
    run=None,
    source_context: str = "",
) -> SourceDocument:
    session = session or requests.Session()
    video_requested = is_video_url(url)
    try:
        assert_public_url(url)
    except SourceError as exc:
        if extract_video and video_requested:
            raise VideoContentUnavailable(
                "VIDEO_ADDRESS_REJECTED",
                "视频地址未通过公网安全检查。",
                attempts=[str(exc)],
            ) from exc
        raise
    host = (urlparse(url).hostname or "").lower()
    if video_requested:
        if extract_video:
            try:
                extraction = extract_video_content_url(url, run=run, source_context=source_context)
                return document_from_video_extraction(extraction, source_url=url)
            except VideoContentUnavailable:
                raise
            except Exception as exc:
                logger.exception("Unexpected video extraction failure")
                raise VideoContentUnavailable(
                    "VIDEO_EXTRACTION_ERROR",
                    "视频正文提取发生内部错误。",
                    attempts=[f"内部错误：{type(exc).__name__}"],
                ) from exc
        if "bilibili.com" in host or host == "b23.tv":
            return _bilibili_video(url, session)
        if "youtube.com" in host or host == "youtu.be":
            return _youtube_video(url, session)
    if host == "github.com" or host.endswith(".github.com"):
        path_parts = [part for part in urlparse(url).path.split("/") if part]
        if len(path_parts) >= 4 and path_parts[2] == "issues" and path_parts[3].isdigit():
            return _github_issue(url, session)
        return _github_repo(url, session)
    if "bilibili.com" in host or host == "b23.tv":
        return _bilibili_video(url, session)
    if "youtube.com" in host or host == "youtu.be":
        return _youtube_video(url, session)
    return _article(url, session)


def fetch_source_documents(
    urls: list[str],
    max_sources: int | None = None,
    on_progress: Callable[[int, str, SourceDocument | None, str], None] | None = None,
    extract_video: bool = True,
    run=None,
    source_context: str = "",
) -> list[SourceDocument]:
    max_sources = min(max_sources or settings.RESEARCH_MAX_SOURCES, settings.RESEARCH_MAX_SOURCES)
    session = requests.Session()
    documents: list[SourceDocument] = []
    for index, url in enumerate(urls[:max_sources], start=1):
        try:
            document = ingest_url(
                url,
                session=session,
                extract_video=extract_video,
                run=run,
                source_context=source_context,
            )
            documents.append(document)
            if on_progress:
                on_progress(index, url, document, "")
        except VideoContentUnavailable:
            raise
        except Exception as exc:
            if on_progress:
                on_progress(index, url, None, str(exc))
    return documents
