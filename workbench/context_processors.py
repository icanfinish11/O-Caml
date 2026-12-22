from __future__ import annotations

from django.conf import settings


def site_context(request):
    user = getattr(request, "user", None)
    active_count = 0
    review_count = 0
    if user and user.is_authenticated:
        active_count = user.research_runs.filter(
            status__in=[
                "queued",
                "researching",
                "verifying",
                "drafting",
            ]
        ).count()
        review_count = user.projects.filter(
            runs__status="completed",
            practices__isnull=True,
        ).distinct().count()
    return {
        "site_name": settings.SITE_NAME,
        "site_tagline": settings.SITE_TAGLINE,
        "nav_active_count": active_count,
        "nav_review_count": review_count,
    }
