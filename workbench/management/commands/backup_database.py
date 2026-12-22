from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "Create a consistent SQLite backup and retain a bounded number of snapshots."

    def add_arguments(self, parser):
        parser.add_argument("--keep", type=int, default=14)
        parser.add_argument("--output-dir", default=str(Path(settings.BASE_DIR) / "backups"))

    def handle(self, *args, **options):
        source = Path(settings.DATABASES["default"]["NAME"])
        if not source.exists():
            raise RuntimeError(f"Database does not exist: {source}")
        output_dir = Path(options["output_dir"])
        output_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        target = output_dir / f"db-{stamp}.sqlite3"
        with sqlite3.connect(source) as src, sqlite3.connect(target) as dst:
            src.backup(dst)
        snapshots = sorted(output_dir.glob("db-*.sqlite3"), key=lambda item: item.stat().st_mtime, reverse=True)
        keep = max(1, options["keep"])
        removed = 0
        for old in snapshots[keep:]:
            old.unlink()
            removed += 1
        self.stdout.write(self.style.SUCCESS(f"Backup created: {target.name}; removed={removed}; retained={min(len(snapshots), keep)}"))
