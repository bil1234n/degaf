"""Request middleware: the app's language for API answers, and friendly upload errors on console pages."""
from django.contrib import messages
from django.shortcuts import redirect
from django.utils import translation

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


APP_LANGUAGES = ("en", "am", "om", "ar")


def app_language(header):
    """The app's language from its Accept-Language header ("am", "om-ET", "ar;q=0.9, en" ...), or None."""
    for part in (header or "").split(","):
        code = part.split(";")[0].strip().lower().replace("_", "-").split("-")[0]
        if code in APP_LANGUAGES:
            return code
        if code:
            return None  # the first language the app asks for is one Degaf doesn't have: keep Django's choice
    return None


class ApiLanguageMiddleware:
    """Answer the mobile app in the language it shows (English, Amharic, Afaan Oromo or Arabic).

    The app sends its language in Accept-Language on every request. Django's LocaleMiddleware only knows the console's
    languages (English and Amharic), so for /api/ requests this picks Afaan Oromo and Arabic too: error messages, plan
    descriptions and other texts then come back translated.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        lang = app_language(request.META.get("HTTP_ACCEPT_LANGUAGE")) if request.path.startswith("/api/") else None
        if lang:
            translation.activate(lang)
            request.LANGUAGE_CODE = lang
        response = self.get_response(request)
        if lang:
            response.headers.setdefault("Content-Language", lang)
        return response
