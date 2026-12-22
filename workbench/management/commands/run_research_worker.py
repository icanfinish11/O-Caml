from __future__ import annotations

import logging
import time

from django.core.management.base import BaseCommand
from django.db import close_old_connections

from workbench.models import ResearchRun
from workbench.services.research import process_run


logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = "Run the single-concurrency O-Caml research worker."

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true", help="Process currently queued jobs, then exit.")
        parser.add_argument("--poll", type=float, default=2.0, help="Polling interval in seconds.")

    def handle(self, *args, **options):
        self.stdout.write("O-Caml worker started.")
        while True:
            close_old_connections()
            run = ResearchRun.objects.filter(status=ResearchRun.Status.QUEUED).order_by("created_at").first()
            if run:
                self.stdout.write(f"Processing run #{run.pk} — {run.project.title}")
                process_run(run.pk)
                if options["once"]:
                    continue
                continue
            if options["once"]:
                self.stdout.write("No queued jobs.")
                return
            time.sleep(max(0.5, options["poll"]))
