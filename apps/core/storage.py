"""Cloudinary media storage.

Every uploaded file (profile photos, certificates, ID documents, portfolio
images, agency logos) is sent to Cloudinary when CLOUDINARY_URL is set in .env:

    CLOUDINARY_URL=cloudinary://<api_key>:<api_secret>@<cloud_name>

Without it, files are stored on local disk (media/ folder) as before.

The stored file name is the Cloudinary path after the cloud name, e.g.
``image/upload/v1733000000/degaf/avatars/2026/12/photo_ab12cd.jpg`` so the
public URL can be rebuilt without an API call.
"""
import os
import re
import uuid

import cloudinary
import cloudinary.exceptions
import cloudinary.uploader
from django.conf import settings
from django.core.files.storage import Storage
from django.utils.deconstruct import deconstructible

IMAGE_EXTENSIONS = {
    ".jpg", ".jpeg", ".jfif", ".png", ".gif", ".webp", ".heic", ".heif", ".avif", ".bmp", ".tif", ".tiff", ".svg",
}
# Formats some phones can't show (iPhone HEIC, AVIF, TIFF, BMP) are converted to JPG on upload.
CONVERT_TO_JPG = {".heic", ".heif", ".avif", ".bmp", ".tif", ".tiff", ".jfif"}


class UploadFailed(Exception):
    """Cloudinary refused or could not receive a file. The message is safe to show to staff."""


@deconstructible
class CloudinaryMediaStorage(Storage):
    def __init__(self, folder=None):
        self.folder = (folder or getattr(settings, "CLOUDINARY_FOLDER", "degaf")).strip("/")
        cloudinary.config(secure=True)  # reads CLOUDINARY_URL from the environment

    @property
    def cloud_name(self):
        return cloudinary.config().cloud_name

    def _resource_type(self, name):
        ext = os.path.splitext(name)[1].lower()
        if ext in IMAGE_EXTENSIONS or ext == ".pdf":
            return "image"  # Cloudinary renders PDFs as images too (previews & thumbnails)
        return "raw"

    def _save(self, name, content):
        # Windows builds upload paths with backslashes (avatars\2026\12\x.jpg); Cloudinary only allows "/".
        name = name.replace("\\", "/")
        base, ext = os.path.splitext(name)
        ext = ext.lower()
        # Cloudinary public ids allow letters, digits and - _ . / only.
        safe_base = re.sub(r"[^A-Za-z0-9_./-]+", "-", base).strip("-./") or "file"
        public_id = f"{self.folder}/{safe_base}_{uuid.uuid4().hex[:8]}"
        resource_type = self._resource_type(name)
        if resource_type == "raw":
            public_id += ext
        options = {}
        if resource_type == "image" and ext in CONVERT_TO_JPG:
            options["format"] = "jpg"
        content.seek(0)
        try:
            result = cloudinary.uploader.upload(
                content, public_id=public_id, resource_type=resource_type, overwrite=False,
                use_filename=False, unique_filename=False, **options,
            )
        except cloudinary.exceptions.Error as exc:
            raise UploadFailed(f"Cloudinary could not store “{os.path.basename(name)}”: {exc}") from exc
        path = f"{result['resource_type']}/upload/v{result['version']}/{result['public_id']}"
        if result.get("format") and resource_type != "raw":
            path += f".{result['format']}"
        return path

    def _open(self, name, mode="rb"):
        import urllib.request
        from django.core.files.base import ContentFile

        with urllib.request.urlopen(self.url(name), timeout=15) as response:  # noqa: S310 - https only
            return ContentFile(response.read(), name=os.path.basename(name))

    def url(self, name):
        if not name:
            return ""
        if name.startswith("http"):
            return name
        return f"https://res.cloudinary.com/{self.cloud_name}/{name}"

    def exists(self, name):
        return False  # names are always unique

    def delete(self, name):
        if not name or "/upload/" not in name:
            return
        resource_type, _, rest = name.partition("/upload/")
        public_id = rest.split("/", 1)[1] if rest.startswith("v") else rest
        if resource_type != "raw":
            public_id = os.path.splitext(public_id)[0]
        try:
            cloudinary.uploader.destroy(public_id, resource_type=resource_type, invalidate=True)
        except Exception:  # noqa: BLE001 - never block a delete because of a CDN error
            pass

    def size(self, name):
        return 0

    def get_available_name(self, name, max_length=None):
        return name


def cloudinary_enabled():
    return bool(os.environ.get("CLOUDINARY_URL"))
