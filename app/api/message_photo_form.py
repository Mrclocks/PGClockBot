"""Reads the optional photo of a «message to a customer» form."""

from __future__ import annotations

from fastapi import Request
from starlette.datastructures import FormData, UploadFile

from app.services.security_policy import content_length_ok
from app.services.staff_dm_photo import NOT_A_PHOTO, checked_photo
from app.services.ticket_answer_message import AnswerUpload
from app.services.ticket_web_answers import UPLOAD_MAX

PHOTO_FIELD = "photo"
# The photo and the other fields of the form.
MAX_BODY_BYTES = UPLOAD_MAX + 256 * 1024


def form_size_ok(request: Request) -> bool:
    """False for a request whose declared size is over the limit, before its body is read."""
    return content_length_ok(request.headers.get("content-length"), MAX_BODY_BYTES)


async def photo_of(form: FormData) -> AnswerUpload | None:
    """The chosen photo, or None; ``ValueError`` for a file that is no photo or too large."""
    upload = form.get(PHOTO_FIELD)
    if not isinstance(upload, UploadFile) or not upload.filename:
        return None
    data = await upload.read(UPLOAD_MAX + 1)
    if not data:
        raise ValueError(NOT_A_PHOTO)
    return checked_photo(data, name=upload.filename)
