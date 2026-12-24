from __future__ import annotations

import base64
import binascii
import hashlib
import logging

from django.conf import settings
from django.core.files.base import ContentFile

from workbench.models import Evidence, EvidenceVisual


logger = logging.getLogger(__name__)


def save_visual_frames(evidence: Evidence, frames: list[dict] | None, *, replace: bool = False) -> int:
    """Persist a small number of already-extracted thumbnails without any network work."""
    max_frames = max(1, min(int(getattr(settings, "EVIDENCE_VISUAL_MAX_FRAMES", 4)), 8))
    max_bytes = max(16 * 1024, int(getattr(settings, "EVIDENCE_VISUAL_MAX_BYTES", 350 * 1024)))
    if replace:
        evidence.visuals.all().delete()
    elif evidence.visuals.exists():
        return evidence.visuals.count()

    saved = 0
    for order, frame in enumerate((frames or [])[:max_frames]):
        if not isinstance(frame, dict):
            continue
        data_url = str(frame.get("data_url") or "")
        prefix = "data:image/jpeg;base64,"
        if not data_url.startswith(prefix):
            continue
        encoded = data_url[len(prefix):]
        if len(encoded) > max_bytes * 2:
            logger.warning("Skipping evidence frame larger than configured limit for evidence=%s", evidence.pk)
            continue
        try:
            content = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError):
            continue
        if not content or len(content) > max_bytes or not content.startswith(b"\xff\xd8\xff"):
            continue
        timestamp = max(0.0, float(frame.get("time") or 0))
        label_seconds = int(timestamp)
        caption = f"视频抽帧 {label_seconds // 60:02d}:{label_seconds % 60:02d}"
        visual = EvidenceVisual(
            evidence=evidence,
            timestamp_seconds=timestamp,
            width=max(0, min(8192, int(frame.get("width") or 0))),
            height=max(0, min(8192, int(frame.get("height") or 0))),
            order=order,
            content_hash=hashlib.sha256(content).hexdigest(),
            caption=caption,
        )
        try:
            visual.image.save(f"frame-{order:02d}.jpg", ContentFile(content), save=False)
            visual.save()
            saved += 1
        except Exception:
            logger.exception("Failed to persist evidence visual for evidence=%s order=%s", evidence.pk, order)
    return saved
