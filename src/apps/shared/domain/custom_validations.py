import datetime
import mimetypes
import uuid
from gettext import gettext as _
from urllib.parse import urlparse

import requests
from linkify_it import LinkifyIt
from linkify_it.tlds import TLDS
from pydantic import BaseModel, HttpUrl
from pydantic import ValidationError as PValidationError
from pydantic_core.core_schema import ValidationInfo
from pydantic_extra_types.color import Color

__all__ = [
    "validate_image",
    "validate_color",
    "validate_audio",
    "extract_history_version",
    "validate_uuid",
    "validate_name",
]

from apps.shared.exception import ValidationError


class InvalidNameError(ValidationError):
    message = _("Name cannot contain links.")


class InvalidImageError(ValidationError):
    message = _("Invalid image.")


class InvalidColorError(ValidationError):
    message = _("Invalid color.")


class InvalidAudioError(ValidationError):
    message = _("Invalid audio file.")


class InvalidUUIDError(ValidationError):
    zero_path = None
    message = _("Invalid uuid value.")


class InvalidUrlError(ValidationError):
    message = _("Invalid URL.")


def validate_image(value: str) -> str:
    if value.startswith("http"):
        type = _get_mimetype_from_url_without_download(value) or _get_mimetype_from_url(value) or ""
        if type.startswith("image/"):
            return value

    if (mimetypes.guess_type(value)[0] or "").startswith("image/"):
        return value
    raise InvalidImageError()


def _get_mimetype_from_url_without_download(value: str) -> str | None:
    try:
        res = urlparse(value)
        path = res.path
        return mimetypes.guess_type(path)[0] or None
    except Exception:
        return None


def _get_mimetype_from_url(value: str) -> str | None:
    try:
        r = requests.head(value)
        return r.headers.get("content-type")
    except Exception:
        return None


# Add the full IANA list and keep the defaults, which include the Unicode "рф"
linkify = LinkifyIt().tlds(TLDS, True)


def validate_name(value: str) -> str:
    # Names appear in emails where clients can turn URLs into links (M2-3376)
    if linkify.test(value):
        raise InvalidNameError()
    return value


def validate_color(value: str | Color) -> str:
    if type(value) is Color:
        return value.as_hex()
    raise InvalidColorError()


def validate_audio(value: str) -> str:
    # validate file format is mp3 or wav
    type_ = mimetypes.guess_type(value)[0] or ""
    supported = (
        "audio/mpeg",
        "audio/wav",
        "audio/x-wav",
        "audio/x-pn-wav",
        "audio/wave",
        "video/mpeg",
        "video/webm",
    )
    if any(type_.startswith(mime_type) for mime_type in supported):
        return value

    raise InvalidAudioError()


def extract_history_version(value: str | None, info: ValidationInfo) -> str | None:
    """
    Requires id_version in values. Format: <uuid4>_<version_str>
    """
    if val := info.data.get("id_version"):
        return val[37:]

    return value


def validate_uuid(value):
    # if none, generate a new id
    if value is None:
        return str(uuid.uuid4())
    if not isinstance(value, str) or not uuid.UUID(value):
        raise InvalidUUIDError()
    return value


def datetime_from_ms(value):
    if isinstance(value, int):
        if (
            value > datetime.datetime(year=2000, month=1, day=1, tzinfo=datetime.timezone.utc).timestamp() * 1000
        ):  # ms, assume date > 2000-01-01
            value = value / 1000  # wtf, rework this
        return datetime.datetime.fromtimestamp(value, datetime.UTC)
    return value


def translate(val):
    lang = "en"
    if isinstance(val, dict):
        return val.get(lang, None)


def array_from_string(comma_separated: bool = False):
    def _array_from_string(val):
        if comma_separated and isinstance(val, list) and len(val) == 1:
            val = val[0]
        if isinstance(val, str):
            if not val:
                return []
            val = val.split(",")
        return val

    return _array_from_string


class UrlValidator(BaseModel):
    url: HttpUrl


def validate_url(possible_url: str) -> str:
    try:
        UrlValidator(url=possible_url)
    except PValidationError as pve:
        raise InvalidUrlError() from pve
    else:
        return possible_url
