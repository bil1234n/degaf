from django.utils.translation import gettext
from rest_framework.exceptions import ValidationError
from rest_framework.views import exception_handler

from .storage import UploadFailed


def api_exception_handler(exc, context):
    """Wrap DRF errors in a consistent envelope: {"error": {...}, "detail": "..."}.

    Field errors stay available under `error.fields` so mobile forms can
    show them next to the right input.
    """
    if isinstance(exc, UploadFailed):  # a photo or document Cloudinary refused: a normal 400, not a crash
        exc = ValidationError({"detail": str(exc)})
    response = exception_handler(exc, context)
    if response is None:
        return response

    data = response.data
    if isinstance(data, dict) and "detail" in data and len(data) == 1:
        message = str(data["detail"])
        fields = {}
    elif isinstance(data, dict):
        fields = data
        first = next(iter(data.values()), "")
        if isinstance(first, list) and first:
            first = first[0]
        message = str(first) if first else gettext("Invalid request.")
    elif isinstance(data, list) and data:
        message, fields = str(data[0]), {}
    else:
        message, fields = gettext("Request failed."), {}

    response.data = {
        "detail": message,
        "error": {"status": response.status_code, "fields": fields},
    }
    return response
