import traceback

from asyncpg import InvalidPasswordError
from ddtrace import tracer
from ddtrace.constants import ERROR_MSG, ERROR_STACK, ERROR_TYPE
from fastapi.encoders import jsonable_encoder
from fastapi.exception_handlers import http_exception_handler
from fastapi.exceptions import RequestValidationError
from starlette import status
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.requests import HTTPConnection, Request
from starlette.responses import JSONResponse, Response

from apps.audit import AuditEvent, EventAction, http_audit_fields, log
from apps.authentication.errors import SessionTokenInvalidError
from apps.shared.domain import ErrorResponse, ErrorResponseMulti
from apps.shared.exception import BaseError
from infrastructure.logger import logger


def _set_trace_exception(exc: Exception, message: str | None = None) -> None:
    span = tracer.current_span()
    if not span:
        return
    if message is None:
        # Default to span.set_exc_info
        span.set_exc_info(type(exc), exc, exc.__traceback__)
    else:
        # Custom message when span.set_exc_info could carry request data
        span.error = 1
        span.set_tag_str(ERROR_TYPE, f"{type(exc).__module__}.{type(exc).__name__}")
        span.set_tag_str(ERROR_MSG, message)
        span.set_tag_str(ERROR_STACK, "".join(traceback.format_tb(exc.__traceback__)))


# Fields to redact by exact match for specific API endpoints
_REDACT_FIELD_NAMES = {
    # Emails
    "POST /logs/notification": {"userid"},
}

# Fields to redact by substring match for all API endpoints
_REDACT_FIELD_SUBSTRINGS = {
    # Names
    "firstname",
    "lastname",
    "nickname",
    "username",
    # Emails
    "email",
    "recipient",
    # Secrets
    "code",
    "password",
    "secret",
    "token",
}

# Redact any fields nested beyond max depth
_REDACT_MAX_DEPTH = 4

# Replacement text for redacted fields
_REDACT_TEXT = "[redacted]"


def _should_redact(name: str, endpoint: str) -> bool:
    # Normalize camelCase and snake_case to alllowercase
    normalized = name.lower().replace("_", "")
    # Redact exact field name match for specific endpoints
    if endpoint in _REDACT_FIELD_NAMES and normalized in _REDACT_FIELD_NAMES[endpoint]:
        return True
    # Redact substring match for all endpoints
    if any(substring in normalized for substring in _REDACT_FIELD_SUBSTRINGS):
        return True
    return False


def _redact(value, loc: tuple = (), endpoint: str = "", depth: int = 0):
    """Strip values that may carry PII or secrets from a rejected request body.

    - `value` -- `input` of a Pydantic error (whole body or rejected body)
    - `loc` -- path to `value`, starting with the `loc` of a Pydantic error
    - `endpoint` -- method and route e.g. "POST /logs/notification"
    - `depth` -- levels descended into original `value`

    Replace with `_REDACT_TEXT` if `loc` matches `_REDACT_FIELD_NAMES` or
    `_REDACT_FIELD_SUBSTRINGS`, or if `depth` exceeds `_REDACT_MAX_DEPTH`.
    """
    if any(isinstance(part, str) and _should_redact(part, endpoint) for part in loc):
        return _REDACT_TEXT
    if depth > _REDACT_MAX_DEPTH:
        return _REDACT_TEXT
    if isinstance(value, dict):
        return {key: _redact(item, loc + (key,), endpoint, depth + 1) for key, item in value.items()}
    if isinstance(value, list):
        return [_redact(item, loc + (index,), endpoint, depth + 1) for index, item in enumerate(value)]
    return value


def custom_base_errors_handler(_: HTTPConnection, error: BaseError) -> JSONResponse:
    """This function is called if the BaseError was raised."""

    logger.warning(error.error, exc_info=error)
    _set_trace_exception(error)

    response = ErrorResponseMulti(
        result=[
            ErrorResponse(
                message=error.error,
                type=error.type,
                path=getattr(error, "path", []),
            )
        ]
    )

    response_dict = response.model_dump(by_alias=True)

    # Add error_code to response if present
    if hasattr(error, "error_code") and error.error_code:
        response_dict["error_code"] = error.error_code

    # Add metadata to response if present
    if hasattr(error, "metadata") and error.metadata:
        response_dict["metadata"] = error.metadata

    return JSONResponse(
        response_dict,
        status_code=error.status_code,
    )


async def session_token_invalid_error_handler(request: HTTPConnection, error: SessionTokenInvalidError) -> JSONResponse:
    """user:session:invalid audit event on 401 from invalid session token.

    ``request`` may be a ``WebSocket`` (e.g. the `/ws/alerts` handshake) as well as an HTTP
    ``Request``, so only fields common to both connection types may be used here.
    """
    await log(
        AuditEvent(
            event_action=EventAction.USER_SESSION_INVALID,
            user_id=error.user_id,
            **http_audit_fields(request, error),
        )
    )
    return custom_base_errors_handler(request, error)


async def starlette_http_exception_handler(request: Request, exc: StarletteHTTPException) -> Response:
    """user:session:invalid audit event on 401 from missing session token in `Authorization` header."""
    if exc.status_code == status.HTTP_401_UNAUTHORIZED:
        await log(
            AuditEvent(
                event_action=EventAction.USER_SESSION_INVALID,
                user_id=None,
                **http_audit_fields(request, exc),
            )
        )
    return await http_exception_handler(request, exc)


def python_base_error_handler(_: Request, error: Exception) -> JSONResponse:
    """This function is called if an Exception was raised."""

    error_message = str(error)
    response = ErrorResponseMulti(result=[ErrorResponse(message=f"Unhandled error: {error_message}")])

    logger.warning(error_message, exc_info=error)
    _set_trace_exception(error)

    return JSONResponse(
        content=jsonable_encoder(response.model_dump(by_alias=True)),
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
    )


def pydantic_validation_errors_handler(request: Request, error: RequestValidationError) -> JSONResponse:
    """This function is called if the Pydantic validation error was raised."""
    errors = []
    this_logger = logger.bind(
        error_location={"file": error.endpoint_file, "line": error.endpoint_line, "function": error.endpoint_function}
    )

    # Custom message to avoid logging unredacted request body
    route_or_url_path = getattr(request.scope.get("route"), "path", request.url.path)
    endpoint = f"{request.method} {route_or_url_path}"
    _set_trace_exception(error, message=f"{len(error.errors())} validation error(s) at {endpoint}")

    for err in error.errors():
        message = err["msg"]
        loc = err["loc"]
        error_type = err["type"]
        field = ".".join(map(str, loc))
        error_input = _redact(err.get("input"), loc, endpoint)
        errors.append(ErrorResponse(message=message, path=list(loc)))

        # Do not provide exc_info to avoid logging unredacted request body
        this_logger.warning(message, extra={"field": field, "type": error_type, "input": error_input})

    response = ErrorResponseMulti(result=errors)
    return JSONResponse(
        content=jsonable_encoder(response.model_dump(by_alias=True)),
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
    )


def sqlalchemy_database_error_handler(
    _: Request, error: TimeoutError | InvalidPasswordError | ConnectionRefusedError
) -> JSONResponse:
    """This function is called if the SQLAlchemy database error was raised."""
    logger.warning(str(error), exc_info=error)
    _set_trace_exception(error)

    response = ErrorResponseMulti(result=[ErrorResponse(message="Internal server error")])

    return JSONResponse(
        content=jsonable_encoder(response.model_dump(by_alias=True)),
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
    )
