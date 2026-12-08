"""Turn a failed photo/document upload on a console page into a message instead of an error page."""
from django.contrib import messages
from django.shortcuts import redirect

from .storage import UploadFailed


class UploadErrorMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_exception(self, request, exception):
        if isinstance(exception, UploadFailed) and request.path.startswith("/console/"):
            messages.error(request, f"{exception} Try a JPG or PNG photo, or a PDF document.")
            return redirect(request.get_full_path())
        return None
