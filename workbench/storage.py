from __future__ import annotations

from django.conf import settings
from django.core.files.storage import FileSystemStorage


class PrivateUploadStorage(FileSystemStorage):
    def __init__(self, *args, **kwargs):
        kwargs.setdefault("location", settings.PRIVATE_UPLOAD_ROOT)
        kwargs.setdefault("base_url", None)
        super().__init__(*args, **kwargs)
