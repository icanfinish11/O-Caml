from __future__ import annotations

import json
from pathlib import Path

from django.core.management.base import BaseCommand
from django.utils import timezone

from workbench.models import VerifiedDossier
from workbench.services.search import canonical_url


class Command(BaseCommand):
    help = "Import a verified evidence dossier and optional reference report from JSON."

    def add_arguments(self, parser):
        parser.add_argument("path")

    def handle(self, *args, **options):
        source = Path(options["path"])
        data = json.loads(source.read_text(encoding="utf-8"))
        url = canonical_url(data.get("canonical_url") or data.get("url") or "")
        if not url:
            raise RuntimeError("Reference dossier requires a valid canonical_url.")
        evidence = data.get("evidence")
        if not isinstance(evidence, list) or not evidence:
            raise RuntimeError("Reference dossier requires at least one evidence item.")
        for item in evidence:
            required = {"title", "url", "source_type", "tier", "excerpt", "locator", "independence_key"}
            missing = required - set(item)
            if missing:
                raise RuntimeError(f"Evidence item missing fields: {sorted(missing)}")
        dossier, created = VerifiedDossier.objects.update_or_create(
            canonical_url=url,
            defaults={
                "title": str(data.get("title") or url)[:240],
                "evidence": evidence,
                "report_data": data.get("report_data") or {},
                "verified_at": timezone.now(),
            },
        )
        action = "created" if created else "updated"
        self.stdout.write(
            self.style.SUCCESS(
                f"Reference dossier {action}: {dossier.title}; evidence={len(evidence)}; report={bool(dossier.report_data)}"
            )
        )
