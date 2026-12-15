"""Secret scrubbing applied to every payload before it is stored."""

import re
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

# Shapes of well-known secrets. A string containing any of them is replaced
# whole. Each pattern is anchored on word boundaries so longer identifiers
# that merely contain the letters are kept.
_SECRET_PATTERN = re.compile(
    "|".join(
        [
            r"\beyJ[A-Za-z0-9_-]{2,}\.eyJ[A-Za-z0-9_-]{2,}\.[A-Za-z0-9_-]{10,}",  # JSON Web Token
            r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b",  # AWS access key ID
            r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----",  # PEM private key
            r"\bgh[pousr]_[A-Za-z0-9]{36}\b",  # GitHub token
            r"\bgithub_pat_[A-Za-z0-9_]{22,}",  # GitHub fine-grained token
            r"\bxox[abposr]-[A-Za-z0-9-]{10,}",  # Slack token
            r"\b[sr]k_(?:live|test)_[A-Za-z0-9]{16,}",  # Stripe secret or restricted key
            r"\bAIza[0-9A-Za-z_-]{35}(?![0-9A-Za-z_-])",  # Google API key
        ]
    )
)


def parse_extra_keys(raw: str | None) -> frozenset[str]:
    """Read a comma-separated list of extra key names to redact."""
    if not raw:
        return frozenset()
    return frozenset(name.strip().lower() for name in raw.split(",") if name.strip())


def _is_secret_string(value: str) -> bool:
    if value[: len(_AUTHORIZATION_PREFIX)].lower() == _AUTHORIZATION_PREFIX:
        return True
    return _SECRET_PATTERN.search(value) is not None


def scrub(value: Any, extra_keys: frozenset[str] = frozenset()) -> Any:
    """Return a scrubbed copy of a JSON value; the input is never modified.

    A key in SECRET_KEYS or extra_keys (exact match, any case) has its whole
    value replaced, even when that value is an object or a list. A string
    starting with "Bearer " (any case) or containing a known secret shape is
    replaced wherever it appears. Keys themselves are never rewritten.
    """
    if isinstance(value, dict):
        return {
            key: REDACTED if key.lower() in SECRET_KEYS or key.lower() in extra_keys
            else scrub(item, extra_keys)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [scrub(item, extra_keys) for item in value]
    if isinstance(value, str) and _is_secret_string(value):
        return REDACTED
    return value
