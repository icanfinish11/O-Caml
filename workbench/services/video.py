from __future__ import annotations

import html
import json
import logging
import re
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

from django.conf import settings


logger = logging.getLogger(__name__)

VIDEO_HOSTS = {
    "bilibili.com",
    "b23.tv",
    "youtube.com",
    "youtu.be",
    "vimeo.com",
    "dailymotion.com",
    "twitch.tv",
    "tiktok.com",
    "instagram.com",
    "x.com",
    "twitter.com",
    "youku.com",
    "iqiyi.com",
    "v.qq.com",
    "douyin.com",
    "ixigua.com",
    "kuaishou.com",
    "xiaohongshu.com",
}
VIDEO_EXTENSIONS = {".mp4", ".webm", ".mov", ".mkv", ".m4v", ".avi"}
AUDIO_EXTENSIONS = {".mp3", ".m4a", ".wav", ".ogg", ".flac", ".aac", ".opus"}
TRANSCRIPT_EXTENSIONS = {".srt", ".vtt", ".txt", ".md"}


class VideoContentUnavailable(RuntimeError):
    def __init__(self, code: str, message: str, attempts: list[str] | None = None, details: dict | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.attempts = attempts or []
        self.details = details or {}

    def to_dict(self) -> dict:
        return {
            "code": self.code,
            "message": self.message,
            "attempts": self.attempts,
            "details": self.details,
        }


@dataclass
class VideoExtraction:
    title: str
    source_url: str
    publisher: str
    duration: float
    method: str
    language: str = ""
    language_probability: float = 0.0
    transcript_segments: list[dict] = field(default_factory=list)
    ocr_rows: list[dict] = field(default_factory=list)
    transcript_chars: int = 0
    ocr_unique_chars: int = 0
    transcript_coverage: float = 0.0
    transcript_attempted: bool = False
    ocr_attempted: bool = False
    attempts: list[str] = field(default_factory=list)
    original_name: str = ""

    @property
    def content_chars(self) -> int:
        texts = [row.get("text", "") for row in self.transcript_segments]
        texts += [text for row in self.ocr_rows for text in row.get("texts", [])]
        return sum(len(clean_content_text(text)) for text in texts)

    def build_excerpt(self, limit: int = 9000) -> str:
        transcript_status = (
            f"转写字数：{self.transcript_chars}"
            if self.transcript_attempted
            else "语音转写：未执行"
        )
        ocr_status = (
            f"画面 OCR 独立字数：{self.ocr_unique_chars}"
            if self.ocr_attempted
            else "画面 OCR：未执行"
        )
        header = (
            f"视频正文提取完成。方式：{self.method}；时长：{self.duration:.1f} 秒；"
            f"语言：{self.language or '未知'}；{transcript_status}；{ocr_status}。"
        )
        transcript = _sample_transcript(self.transcript_segments, max_chars=5600)
        ocr = _sample_ocr(self.ocr_rows, max_chars=2400)
        parts = [header]
        if transcript:
            parts.append("【带时间戳转写】\n" + transcript)
        if ocr:
            parts.append("【关键帧画面文字 OCR】\n" + ocr)
        return "\n\n".join(parts)[:limit]


def _clean_content_text(text: str) -> str:
    return re.sub(r"[^0-9A-Za-z\u3040-\u30ff\u3400-\u9fff]", "", text or "")


def is_video_url(url: str) -> bool:
    parsed = urlparse(url or "")
    host = (parsed.hostname or "").lower().removeprefix("www.")
    if any(host == allowed or host.endswith(f".{allowed}") for allowed in VIDEO_HOSTS):
        return True
    return Path(parsed.path).suffix.lower() in VIDEO_EXTENSIONS


def classify_upload(filename: str) -> str | None:
    suffix = Path(filename or "").suffix.lower()
    if suffix in VIDEO_EXTENSIONS:
        return "video"
    if suffix in AUDIO_EXTENSIONS:
        return "audio"
    if suffix in TRANSCRIPT_EXTENSIONS:
        return "transcript"
    return None


def _format_time(seconds: float) -> str:
    seconds = max(0, int(seconds))
    return f"{seconds // 60:02d}:{seconds % 60:02d}"


def _sample_transcript(rows: list[dict], max_chars: int = 5600) -> str:
    lines = [f"[{_format_time(float(row.get('start', 0)))}] {row.get('text', '').strip()}" for row in rows if row.get("text")]
    if not lines:
        return ""
    full = "\n".join(lines)
    if len(full) <= max_chars:
        return full
    average = max(20, len(full) // len(lines))
    keep = max(8, max_chars // average)
    step = max(1, len(lines) // keep)
    return "\n".join(lines[::step])[:max_chars]


def _sample_ocr(rows: list[dict], max_chars: int = 2400) -> str:
    lines = [
        f"[{_format_time(float(row.get('time', 0)))}] {' | '.join(row.get('texts', []))}"
        for row in rows
        if row.get("texts")
    ]
    return "\n".join(lines)[:max_chars]


def _ytdlp_base() -> list[str]:
    command = [
        sys.executable,
        "-m",
        "yt_dlp",
        "--no-config",
        "--no-playlist",
        "--no-warnings",
        "--socket-timeout",
        str(settings.VIDEO_DOWNLOAD_TIMEOUT),
        "--retries",
        "1",
        "--fragment-retries",
        "1",
    ]
    cookies = (getattr(settings, "YTDLP_COOKIES_FILE", "") or "").strip()
    if cookies and Path(cookies).exists():
        command += ["--cookies", cookies]
    proxy = (getattr(settings, "YTDLP_PROXY", "") or "").strip()
    if proxy:
        command += ["--proxy", proxy]
    impersonate = (getattr(settings, "YTDLP_IMPERSONATE", "") or "").strip()
    if impersonate and impersonate != "none":
        command += ["--impersonate", impersonate]
    return command


def _classify_ytdlp_failure(stderr: str) -> str:
    lowered = (stderr or "").lower()
    if "412" in lowered:
        return "RATE_LIMITED"
    if "403" in lowered or "forbidden" in lowered:
        return "ACCESS_DENIED"
    if "login" in lowered or "sign in" in lowered or "cookies" in lowered:
        return "LOGIN_REQUIRED"
    if "unsupported url" in lowered:
        return "UNSUPPORTED_VIDEO"
    if "private" in lowered or "unavailable" in lowered:
        return "VIDEO_UNAVAILABLE"
    if "timed out" in lowered or "timeout" in lowered:
        return "TIMEOUT"
    return "DOWNLOAD_FAILED"


def _run_ytdlp(args: list[str], timeout: int) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(
            _ytdlp_base() + args,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise VideoContentUnavailable("TIMEOUT", "视频平台响应超时。") from exc


TRANSIENT_VIDEO_ERRORS = {"RATE_LIMITED", "TIMEOUT", "DOWNLOAD_FAILED"}


def _with_retry(label: str, attempts: list[str], operation):
    max_attempts = max(1, settings.VIDEO_DOWNLOAD_MAX_ATTEMPTS)
    for attempt in range(1, max_attempts + 1):
        try:
            return operation()
        except VideoContentUnavailable as exc:
            attempts.extend(exc.attempts)
            if exc.code not in TRANSIENT_VIDEO_ERRORS or attempt >= max_attempts:
                raise VideoContentUnavailable(
                    exc.code,
                    exc.message,
                    attempts=list(dict.fromkeys(attempts)),
                    details=exc.details,
                ) from exc
            delay = settings.VIDEO_RETRY_BACKOFF_SECONDS * (2 ** (attempt - 1))
            attempts.append(f"{label}第 {attempt} 次失败（{exc.code}），{delay:g} 秒后重试")
            time.sleep(delay)
    raise VideoContentUnavailable("DOWNLOAD_FAILED", "视频平台操作失败。", attempts=attempts)


def _probe_url(url: str) -> dict:
    result = _run_ytdlp(
        ["--skip-download", "--dump-single-json", "--no-progress", url],
        timeout=max(25, settings.VIDEO_DOWNLOAD_TIMEOUT + 10),
    )
    if result.returncode != 0:
        code = _classify_ytdlp_failure(result.stderr)
        message = {
            "RATE_LIMITED": "视频平台返回 412，当前出口被暂时限流。",
            "ACCESS_DENIED": "视频平台拒绝下载请求（403）。",
            "LOGIN_REQUIRED": "该视频需要登录或 Cookie 才能读取。",
            "UNSUPPORTED_VIDEO": "yt-dlp 不支持该视频站点。",
            "VIDEO_UNAVAILABLE": "视频不可用、已删除或为私密内容。",
            "TIMEOUT": "视频元数据读取超时。",
        }.get(code, "无法读取视频元数据。")
        raise VideoContentUnavailable(code, message, attempts=[f"yt-dlp 元数据探测失败：{code}"])
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise VideoContentUnavailable("DOWNLOAD_FAILED", "视频元数据解析失败。") from exc


def _parse_subtitle_file(path: Path) -> list[dict]:
    text = path.read_text(encoding="utf-8-sig", errors="replace").replace("\r\n", "\n")
    timestamp = re.compile(r"(\d{1,2}:\d{2}:\d{2}[.,]\d{3}|\d{1,2}:\d{2}[.,]\d{3})\s+-->\s+(\d{1,2}:\d{2}:\d{2}[.,]\d{3}|\d{1,2}:\d{2}[.,]\d{3})")

    def seconds(value: str) -> float:
        parts = value.replace(",", ".").split(":")
        numbers = [float(part) for part in parts]
        if len(numbers) == 3:
            return numbers[0] * 3600 + numbers[1] * 60 + numbers[2]
        return numbers[0] * 60 + numbers[1]

    rows = []
    for block in re.split(r"\n\s*\n", text):
        lines = [line.strip() for line in block.splitlines() if line.strip()]
        timing_index = next((index for index, line in enumerate(lines) if "-->" in line), None)
        if timing_index is None:
            continue
        match = timestamp.search(lines[timing_index])
        if not match:
            continue
        content = " ".join(lines[timing_index + 1 :])
        content = html.unescape(re.sub(r"<[^>]+>", " ", content))
        content = re.sub(r"\s+", " ", content).strip()
        if not content:
            continue
        rows.append({"start": seconds(match.group(1)), "end": seconds(match.group(2)), "text": content})
    return rows


def _download_subtitles(url: str, work_dir: Path, probes: dict) -> list[dict]:
    if not (probes.get("subtitles") or probes.get("automatic_captions")):
        return []
    template = str(work_dir / "subtitle.%(ext)s")
    result = _run_ytdlp(
        [
            "--skip-download",
            "--write-subs",
            "--write-auto-subs",
            "--sub-format",
            "vtt/srt/best",
            "--sub-langs",
            "zh-Hans,zh-CN,zh-Hant,zh-TW,zh.*,ai-zh,en.*,ja.*",
            "--no-progress",
            "-o",
            template,
            url,
        ],
        timeout=max(30, settings.VIDEO_DOWNLOAD_TIMEOUT + 10),
    )
    if result.returncode != 0:
        return []
    rows: list[dict] = []
    for path in sorted(work_dir.glob("subtitle*")):
        if path.suffix.lower() not in {".vtt", ".srt"}:
            continue
        rows.extend(_parse_subtitle_file(path))
        if rows:
            break
    return rows


def _download_media(url: str, work_dir: Path, video_only: bool = False) -> Path:
    template = str(work_dir / "media.%(ext)s")
    selector = (
        "bestvideo[height<=480][ext=mp4]/bestvideo[height<=480]/best[height<=480][ext=mp4]/best[height<=480]/worst"
        if video_only
        else "bestaudio[ext=m4a]/bestaudio[ext=mp3]/bestaudio/worst[height<=480]/worst"
    )
    result = _run_ytdlp(
        [
            "--no-progress",
            "--max-filesize",
            "250M",
            "-f",
            selector,
            "-o",
            template,
            url,
        ],
        timeout=max(45, settings.VIDEO_DOWNLOAD_TIMEOUT * 4),
    )
    if result.returncode != 0:
        code = _classify_ytdlp_failure(result.stderr)
        raise VideoContentUnavailable(code, "视频媒体下载失败。", attempts=[f"媒体下载失败：{code}"])
    candidates = [path for path in work_dir.glob("media.*") if path.suffix.lower() not in {".part", ".ytdl"}]
    if not candidates:
        raise VideoContentUnavailable("TOO_LARGE", "视频超过单任务下载大小上限。", attempts=["媒体超过 250MB 限制"])
    candidate = candidates[0]
    if candidate.stat().st_size > settings.VIDEO_MAX_DOWNLOAD_BYTES:
        raise VideoContentUnavailable("TOO_LARGE", "视频超过单任务下载大小上限。", attempts=["媒体超过下载大小限制"])
    return candidate


def _run_video_worker(args: list[str], output_path: Path, timeout: int, code: str) -> dict:
    try:
        result = subprocess.run(
            [sys.executable, "-m", "workbench.video_worker", *args, str(output_path)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise VideoContentUnavailable(code, "视频内容提取超时。", attempts=["重任务处理超时"]) from exc
    if result.returncode != 0 or not output_path.exists():
        stderr = (result.stderr or "").lower()
        reason = "RESOURCE_EXHAUSTED" if result.returncode in {-9, 137} or "memory" in stderr else code
        raise VideoContentUnavailable(reason, "视频转写或画面文字提取失败。", attempts=[f"内容提取失败：{reason}"])
    return json.loads(output_path.read_text(encoding="utf-8"))


def _transcribe(media_path: Path, work_dir: Path) -> dict:
    model_path = Path(settings.WHISPER_MODEL_PATH)
    if not model_path.exists() or not (model_path / "model.bin").exists():
        raise VideoContentUnavailable("ASR_MODEL_MISSING", "本地语音识别模型尚未安装。", attempts=["未找到 faster-whisper-base 模型"])
    output_path = work_dir / "asr.json"
    return _run_video_worker(
        [
            "asr",
            str(media_path),
            "--model-path",
            str(model_path),
            "--threads",
            str(settings.VIDEO_ASR_CPU_THREADS),
            "--max-duration",
            str(settings.VIDEO_MAX_DURATION_SECONDS),
        ],
        output_path,
        timeout=settings.VIDEO_ASR_TIMEOUT_SECONDS,
        code="ASR_FAILED",
    )


def _ocr(media_path: Path, work_dir: Path) -> dict:
    output_path = work_dir / "ocr.json"
    return _run_video_worker(
        ["ocr", str(media_path), "--max-frames", str(settings.VIDEO_OCR_MAX_FRAMES)],
        output_path,
        timeout=settings.VIDEO_OCR_TIMEOUT_SECONDS,
        code="OCR_FAILED",
    )


def _probe_local(media_path: Path, work_dir: Path) -> dict:
    output_path = work_dir / "probe.json"
    return _run_video_worker(
        ["probe", str(media_path)],
        output_path,
        timeout=60,
        code="PROBE_FAILED",
    )


def _evaluate_transcript(rows: list[dict], duration: float) -> tuple[bool, int, float]:
    texts = [row.get("text", "") for row in rows]
    chars = sum(len(_clean_content_text(text)) for text in texts)
    coverage = sum(max(0.0, float(row.get("end", 0)) - float(row.get("start", 0))) for row in rows)
    minimum_coverage = min(30.0, max(5.0, duration * 0.1)) if duration > 60 else 0.0
    ready = chars >= 80 and coverage >= minimum_coverage
    return ready, chars, coverage


def _evaluate_ocr(rows: list[dict]) -> tuple[bool, int]:
    unique: list[str] = []
    seen = set()
    for row in rows:
        for text in row.get("texts", []):
            cleaned = clean_ocr_text(text)
            if cleaned and cleaned not in seen:
                seen.add(cleaned)
                unique.append(cleaned)
    chars = sum(len(_clean_content_text(text)) for text in unique)
    ready = len([row for row in rows if row.get("texts")]) >= 3 and chars >= 80
    return ready, chars


def clean_ocr_text(text: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", text or ""))).strip()


def _build_extraction(
    *,
    title: str,
    source_url: str,
    publisher: str,
    duration: float,
    method: str,
    language: str = "",
    language_probability: float = 0.0,
    transcript_rows: list[dict] | None = None,
    ocr_rows: list[dict] | None = None,
    attempts: list[str] | None = None,
    original_name: str = "",
    transcript_attempted: bool = False,
    ocr_attempted: bool = False,
) -> VideoExtraction:
    transcript_rows = transcript_rows or []
    ocr_rows = ocr_rows or []
    _, transcript_chars, coverage = _evaluate_transcript(transcript_rows, duration)
    _, ocr_chars = _evaluate_ocr(ocr_rows)
    return VideoExtraction(
        title=title,
        source_url=source_url,
        publisher=publisher,
        duration=duration,
        method=method,
        language=language,
        language_probability=language_probability,
        transcript_segments=transcript_rows,
        ocr_rows=ocr_rows,
        transcript_chars=transcript_chars,
        ocr_unique_chars=ocr_chars,
        transcript_coverage=coverage,
        transcript_attempted=transcript_attempted,
        ocr_attempted=ocr_attempted,
        attempts=attempts or [],
        original_name=original_name,
    )


def extract_video_content_url(url: str) -> VideoExtraction:
    attempts: list[str] = []
    probes = _with_retry("视频探测", attempts, lambda: _probe_url(url))
    duration = float(probes.get("duration") or 0)
    if duration > settings.VIDEO_MAX_DURATION_SECONDS:
        raise VideoContentUnavailable("TOO_LONG", "视频超过单任务时长上限。", attempts=[f"视频时长 {duration:.0f} 秒，超过限制"])
    title = str(probes.get("title") or url)
    publisher = str(probes.get("uploader") or (urlparse(url).hostname or "video"))
    with tempfile.TemporaryDirectory(prefix="ocaml-video-") as temp_dir:
        work_dir = Path(temp_dir)
        transcript_rows: list[dict] = []
        ocr_rows: list[dict] = []
        language = ""
        language_probability = 0.0
        try:
            subtitle_rows = _download_subtitles(url, work_dir, probes)
            if subtitle_rows:
                ready, chars, _ = _evaluate_transcript(subtitle_rows, duration)
                attempts.append(f"公开字幕：{len(subtitle_rows)} 条，{chars} 字，{'可用' if ready else '不足'}")
                if ready:
                    return _build_extraction(
                        title=title,
                        source_url=url,
                        publisher=publisher,
                        duration=duration,
                        method="subtitles",
                        transcript_rows=subtitle_rows,
                        attempts=attempts,
                        transcript_attempted=True,
                    )
            else:
                attempts.append("未发现可用的公开字幕轨")

            media_path: Path | None = None
            try:
                media_path = _with_retry(
                    "音频下载",
                    attempts,
                    lambda: _download_media(url, work_dir, video_only=False),
                )
                asr = _transcribe(media_path, work_dir)
                transcript_rows = asr.get("segments") or []
                language = str(asr.get("language") or "")
                language_probability = float(asr.get("language_probability") or 0)
                duration = float(asr.get("duration") or duration)
                ready, chars, coverage = _evaluate_transcript(transcript_rows, duration)
                attempts.append(f"音频转写：{len(transcript_rows)} 段，{chars} 字，覆盖约 {coverage:.0f} 秒，{'可用' if ready else '不足'}")
                if ready:
                    return _build_extraction(
                        title=title,
                        source_url=url,
                        publisher=publisher,
                        duration=duration,
                        method="asr",
                        language=language,
                        language_probability=language_probability,
                        transcript_rows=transcript_rows,
                        ocr_rows=ocr_rows,
                        attempts=attempts,
                        transcript_attempted=True,
                    )
            except VideoContentUnavailable as exc:
                attempts.append(f"音频转写失败：{exc.code}")

            video_path = None
            try:
                video_path = _with_retry(
                    "低清视频下载",
                    attempts,
                    lambda: _download_media(url, work_dir, video_only=True),
                )
            except VideoContentUnavailable as exc:
                attempts.append(f"低清视频下载失败：{exc.code}")
            if video_path is not None:
                ocr = _ocr(video_path, work_dir)
                ocr_rows = ocr.get("rows") or []
                ocr_ready, ocr_chars = _evaluate_ocr(ocr_rows)
                attempts.append(f"关键帧 OCR：{ocr.get('frames_with_text', 0)} 帧有字，{ocr_chars} 个独立字，{'可用' if ocr_ready else '不足'}")
                if ocr_ready:
                    return _build_extraction(
                        title=title,
                        source_url=url,
                        publisher=publisher,
                        duration=duration,
                        method="ocr",
                        transcript_rows=transcript_rows,
                        ocr_rows=ocr_rows,
                        attempts=attempts,
                        transcript_attempted=True,
                        ocr_attempted=True,
                    )
            raise VideoContentUnavailable("NO_READABLE_CONTENT", "未提取到足够的对白字幕、语音转写或画面文字。", attempts=attempts)
        finally:
            pass


def extract_video_content_local(media_path: str, title: str, original_name: str = "") -> VideoExtraction:
    path = Path(media_path)
    attempts: list[str] = []
    with tempfile.TemporaryDirectory(prefix="ocaml-video-") as temp_dir:
        work_dir = Path(temp_dir)
        probe = _probe_local(path, work_dir)
        duration = float(probe.get("duration") or 0)
        if duration > settings.VIDEO_MAX_DURATION_SECONDS:
            raise VideoContentUnavailable("TOO_LONG", "上传媒体超过单任务时长上限。", attempts=[f"媒体时长 {duration:.0f} 秒，超过限制"])
        transcript_rows: list[dict] = []
        language = ""
        language_probability = 0.0
        if probe.get("has_audio"):
            try:
                asr = _transcribe(path, work_dir)
                transcript_rows = asr.get("segments") or []
                language = str(asr.get("language") or "")
                language_probability = float(asr.get("language_probability") or 0)
                duration = float(asr.get("duration") or duration)
                ready, chars, coverage = _evaluate_transcript(transcript_rows, duration)
                attempts.append(f"上传媒体转写：{len(transcript_rows)} 段，{chars} 字，覆盖约 {coverage:.0f} 秒，{'可用' if ready else '不足'}")
                if ready:
                    return _build_extraction(
                        title=title,
                        source_url="",
                        publisher="用户上传",
                        duration=duration,
                        method="asr",
                        language=language,
                        language_probability=language_probability,
                        transcript_rows=transcript_rows,
                        attempts=attempts,
                        original_name=original_name,
                        transcript_attempted=True,
                    )
            except VideoContentUnavailable as exc:
                attempts.append(f"上传媒体转写失败：{exc.code}")
        if probe.get("has_video"):
            try:
                ocr = _ocr(path, work_dir)
                ocr_rows = ocr.get("rows") or []
                ocr_ready, ocr_chars = _evaluate_ocr(ocr_rows)
                attempts.append(f"上传媒体 OCR：{ocr.get('frames_with_text', 0)} 帧有字，{ocr_chars} 个独立字，{'可用' if ocr_ready else '不足'}")
                if ocr_ready:
                    return _build_extraction(
                        title=title,
                        source_url="",
                        publisher="用户上传",
                        duration=duration,
                        method="ocr",
                        transcript_rows=transcript_rows,
                        ocr_rows=ocr_rows,
                        attempts=attempts,
                        original_name=original_name,
                        transcript_attempted=True,
                        ocr_attempted=True,
                    )
            except VideoContentUnavailable as exc:
                attempts.append(f"上传媒体 OCR 失败：{exc.code}")
        raise VideoContentUnavailable("NO_READABLE_CONTENT", "上传材料没有提取到足够的对白、语音或画面文字。", attempts=attempts)


def extract_uploaded_transcript(path: str, title: str, original_name: str = "") -> VideoExtraction:
    file_path = Path(path)
    suffix = file_path.suffix.lower()
    if suffix in {".srt", ".vtt"}:
        rows = _parse_subtitle_file(file_path)
        duration = max((float(row.get("end", 0)) for row in rows), default=0.0)
        text = " ".join(row.get("text", "") for row in rows)
    else:
        text = file_path.read_text(encoding="utf-8-sig", errors="replace")
        rows = [{"start": 0, "end": 0, "text": text}]
        duration = 0
    chars = len(_clean_content_text(text))
    if chars < 60:
        raise VideoContentUnavailable("TRANSCRIPT_TOO_SHORT", "上传的字幕或文字稿内容过少。", attempts=[f"文字稿仅 {chars} 字"])
    if len(rows) == 1 and rows[0].get("start") == 0 and rows[0].get("end") == 0:
        rows = [{"start": 0, "end": 0, "text": text.strip()}]
    return _build_extraction(
        title=f"上传文字稿 · {title}",
        source_url="",
        publisher="用户上传",
        duration=duration,
        method="uploaded_transcript",
        transcript_rows=rows,
        attempts=[f"上传文字稿：{chars} 字"],
        original_name=original_name,
        transcript_attempted=True,
    )
