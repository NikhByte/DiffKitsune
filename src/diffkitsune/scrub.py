"""Secret scrubbing applied to every payload before it is stored."""

from typing import Any

SECRET_KEYS = frozenset(
    {
        "authorization",
        "api_key",
        "apikey",
        "token",
        "access_token",
        "refresh_token",
        "password",
        "secret",
        "client_secret",
    }
)
REDACTED = "[REDACTED]"
_AUTHORIZATION_PREFIX = "bearer "


def scrub(value: Any) -> Any:
    """Return a scrubbed copy of a JSON value; the input is never modified.

    A key in SECRET_KEYS (exact match, any case) has its whole value replaced,
    even when that value is an object or a list. A string starting with
    "Bearer " (any case) is replaced wherever it appears.
    """
    if isinstance(value, dict):
        return {
            key: REDACTED if key.lower() in SECRET_KEYS else scrub(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [scrub(item) for item in value]
    if isinstance(value, str) and value[: len(_AUTHORIZATION_PREFIX)].lower() == _AUTHORIZATION_PREFIX:
        return REDACTED
    return value
