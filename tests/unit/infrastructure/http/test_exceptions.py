from types import SimpleNamespace

import pytest
from ddtrace.constants import ERROR_MSG, ERROR_TYPE
from fastapi.exceptions import RequestValidationError
from pytest_mock import MockerFixture
from starlette.requests import Request

from infrastructure.http.exceptions import _redact, pydantic_validation_errors_handler

EMAIL = "tom@gettingcurious.com"
DEVICE_ID = "123456789"


def _make_request(method: str, path: str, route: str) -> Request:
    return Request(
        {"type": "http", "method": method, "path": path, "headers": [], "route": SimpleNamespace(path=route)}
    )


def _make_error(body: dict) -> RequestValidationError:
    """Model-level validation error that reports the whole body as input."""
    return RequestValidationError([{"type": "value_error", "loc": ("body",), "msg": "Value error", "input": body}])


@pytest.mark.parametrize(
    "value,expected",
    (
        # Field names and camelCase aliases, matched by substring
        (
            {"email": EMAIL, "lastName": "Lee", "prevPassword": "hunter2", "device_id": DEVICE_ID},
            {"email": "[redacted]", "lastName": "[redacted]", "prevPassword": "[redacted]", "device_id": DEVICE_ID},
        ),
        # Nested inside lists
        (
            {"users": [{"email": EMAIL, "role": "manager"}]},
            {"users": [{"email": "[redacted]", "role": "manager"}]},
        ),
        # Beyond max depth
        (
            {"a": {"b": {"c": {"d": {"e": EMAIL}}}}},
            {"a": {"b": {"c": {"d": {"e": "[redacted]"}}}}},
        ),
    ),
)
def test_redact(value: dict, expected: dict):
    assert _redact(value) == expected


@pytest.mark.parametrize(
    "loc,expected",
    (
        (("path", "user_email"), "[redacted]"),
        (("body", "reportRecipients", 0), "[redacted]"),
        (("body", "timezone"), "value"),
    ),
)
def test_redact__loc(loc: tuple, expected: str):
    assert _redact("value", loc) == expected


def test_redact__endpoint():
    body = {"user_id": EMAIL}
    assert _redact(body, (), "POST /logs/notification") == {"user_id": "[redacted]"}
    assert _redact(body, (), "POST /applets") == body


def test_pydantic_validation_errors_handler(mocker: MockerFixture):
    logger = mocker.patch("infrastructure.http.exceptions.logger")
    span = mocker.patch("infrastructure.http.exceptions.tracer").current_span.return_value
    request = _make_request("POST", "/logs/notification", "/logs/notification")

    response = pydantic_validation_errors_handler(request, _make_error({"user_id": EMAIL, "device_id": DEVICE_ID}))

    assert response.status_code == 422
    assert logger.bind.return_value.warning.call_args.kwargs == {
        "extra": {"field": "body", "type": "value_error", "input": {"user_id": "[redacted]", "device_id": DEVICE_ID}}
    }
    span.set_exc_info.assert_not_called()
    span.set_tag_str.assert_any_call(ERROR_TYPE, "fastapi.exceptions.RequestValidationError")
    span.set_tag_str.assert_any_call(ERROR_MSG, "1 validation error(s) at POST /logs/notification")
    assert EMAIL not in str(span.mock_calls)


def test_pydantic_validation_errors_handler__route_template(mocker: MockerFixture):
    """Span message uses the route template, not a URL path that carries a transfer key."""
    span = mocker.patch("infrastructure.http.exceptions.tracer").current_span.return_value
    route = "/applets/{applet_id}/transferOwnership/{key}"
    applet_id = "00000000-0000-0000-0000-000000000000"
    key = "should-not-be-logged"
    request = _make_request("POST", f"/applets/{applet_id}/transferOwnership/{key}", route)

    pydantic_validation_errors_handler(request, _make_error({}))

    span.set_tag_str.assert_any_call(ERROR_MSG, f"1 validation error(s) at POST {route}")
    assert key not in str(span.mock_calls)
