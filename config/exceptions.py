import logging

from rest_framework.exceptions import Throttled
from rest_framework.views import exception_handler

log = logging.getLogger(__name__)


def api_exception_handler(exc, context):
    response = exception_handler(exc, context)

    if isinstance(exc, Throttled) and response is not None:
        wait = int(exc.wait) if exc.wait else None
        minutes = f"{wait // 60} min {wait % 60}s" if wait and wait >= 60 else None
        message = (
            f"Too many requests. Please wait {minutes or f'{wait} seconds'} and try again."
            if wait
            else "Too many requests. Please try again later."
        )
        response.data = {"error": message, "retry_after": wait, "reason": "throttled"}
        if wait:
            response["Retry-After"] = str(wait)
        log.warning("Request throttled, wait=%ss", wait)

    return response