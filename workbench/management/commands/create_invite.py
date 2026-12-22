from __future__ import annotations

from datetime import timedelta

from django.contrib.auth.models import User
from django.core.management.base import BaseCommand
from django.utils import timezone

from workbench.models import InviteCode


class Command(BaseCommand):
    help = "Create an invitation code for O-Caml."

    def add_arguments(self, parser):
        parser.add_argument("--uses", type=int, default=1)
        parser.add_argument("--days", type=int, default=14)
        parser.add_argument("--note", default="")
        parser.add_argument("--owner", default="")

    def handle(self, *args, **options):
        owner = User.objects.filter(username=options["owner"]).first() if options["owner"] else None
        invite = InviteCode.objects.create(
            note=options["note"],
            created_by=owner,
            max_uses=max(1, options["uses"]),
            expires_at=timezone.now() + timedelta(days=max(1, options["days"])),
        )
        self.stdout.write(self.style.SUCCESS(f"Invite code: {invite.code}"))
