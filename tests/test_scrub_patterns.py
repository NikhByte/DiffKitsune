"""Value-pattern redaction and extra key names.

Secret-shaped samples are assembled at run time so that no token-shaped
literal sits in the repository, where secret scanners would flag it.
"""

import base64
import json

import pytest

from diffkitsune.scrub import REDACTED, parse_extra_keys, scrub


def _b64(data: dict) -> str:
    return base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip("=")


ALNUM = "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8s9T0"

POSITIVE = {
    "jwt": f"{_b64({'alg': 'HS256'})}.{_b64({'sub': 'user-482'})}.{ALNUM[:30]}",
    "aws_akia": "AK" + "IA" + "ABCDEFGHIJ234567",
    "aws_asia": "AS" + "IA" + "QRSTUVWXYZ234567",
    "pem": "-----BEGIN " + "RSA PRIVATE KEY-----\nMIIEow...\n-----END RSA PRIVATE KEY-----",
    "pem_plain": "-----BEGIN " + "PRIVATE KEY-----",
    "github_ghp": "gh" + "p_" + ALNUM[:36],
    "github_gho": "gh" + "o_" + ALNUM[:36],
    "github_ghs": "gh" + "s_" + ALNUM[:36],
    "github_pat": "github" + "_pat_" + "11ABCDEFG0123456789_abcdefghijklmnop",
    "slack_bot": "xo" + "xb-" + "1234567890-abcdefghij",
    "slack_user": "xo" + "xp-" + "12345-67890-abcdef",
    "stripe_live": "sk" + "_live_" + ALNUM[:24],
    "stripe_test": "sk" + "_test_" + ALNUM[:24],
    "stripe_restricted": "rk" + "_live_" + ALNUM[:20],
    "google": "AI" + "za" + "SyA1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q",
    "embedded_in_url": (
        "https://api.example.com/v1?key=" + "AI" + "za" + "SyA1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q&x=1"
    ),
    "embedded_in_log": "auth failed for token " + "gh" + "p_" + ALNUM[:36] + " at 10:42",
}

NEGATIVE = {
    "uuid": "12345678-1234-5678-1234-567812345678",
    "sha256": "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08",
    "base64_image": (
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
    ),
    "prose": "The skeleton key opened the private office; tokens were handed out at noon.",
    "akia_too_short": "AK" + "IA" + "ABC123",
    "akia_inside_word": "XAK" + "IA" + "ABCDEFGHIJ234567",
    "ghp_short": "gh" + "p_" + "abc123",
    "jwt_like_version": "eyJ.eyJ.x",
    "sk_prefix_only": "sk" + "_live_" + "short",
    "slack_short": "xo" + "xb-" + "123",
    "begin_public_key": "-----BEGIN PUBLIC KEY-----",
    "aiza_short": "AI" + "za" + "Sy123",
    "email": "ada@example.com",
    "number_string": "4111 1111 1111 1111",
    "empty": "",
}


@pytest.mark.parametrize("name", sorted(POSITIVE))
def test_secret_shaped_values_are_redacted_whole(name: str) -> None:
    assert scrub({"note": POSITIVE[name]}) == {"note": REDACTED}


@pytest.mark.parametrize("name", sorted(NEGATIVE))
def test_ordinary_values_are_kept(name: str) -> None:
    assert scrub({"note": NEGATIVE[name]}) == {"note": NEGATIVE[name]}


def test_patterns_apply_at_any_depth_and_inside_arrays() -> None:
    secret = POSITIVE["aws_akia"]
    payload = {"a": {"b": [1, secret, {"c": [secret]}]}, "keep": "plain"}

    assert scrub(payload) == {"a": {"b": [1, REDACTED, {"c": [REDACTED]}]}, "keep": "plain"}


def test_keys_are_never_rewritten() -> None:
    secret = POSITIVE["github_ghp"]

    assert scrub({secret: "value"}) == {secret: "value"}


def test_non_string_values_are_untouched() -> None:
    payload = {"n": 1, "f": 1.5, "b": True, "z": None, "l": [], "o": {}}

    assert scrub(payload) == payload


def test_extra_keys_are_redacted_in_any_case() -> None:
    extra = parse_extra_keys(" Session_Cookie, ssn ,,")

    assert extra == frozenset({"session_cookie", "ssn"})
    assert scrub({"SESSION_COOKIE": "abc", "nested": {"Ssn": {"x": 1}}, "plan": "pro"}, extra) == {
        "SESSION_COOKIE": REDACTED,
        "nested": {"Ssn": REDACTED},
        "plan": "pro",
    }


@pytest.mark.parametrize("raw", [None, "", " , ,"])
def test_empty_extra_keys(raw) -> None:
    assert parse_extra_keys(raw) == frozenset()


def test_extra_keys_add_to_the_built_in_list() -> None:
    assert scrub({"password": "x", "ssn": "y"}, parse_extra_keys("ssn")) == {
        "password": REDACTED,
        "ssn": REDACTED,
    }


# Through the server


def test_server_redacts_patterns_and_env_keys_before_storing(tmp_path, monkeypatch, caplog) -> None:
    from test_server import LiveServer

    from diffkitsune import storage

    monkeypatch.setenv("DIFFKITSUNE_REDACT_KEYS", "ssn")
    db = tmp_path / "diffkitsune.db"
    jwt, aws = POSITIVE["jwt"], POSITIVE["aws_akia"]
    event = {
        "session_id": "sess_p", "session_name": "p", "seq": 0, "step": "s",
        "payload": {"ssn": "123-45-6789", "note": jwt, "keys": [aws], "plan": "pro"},
    }
    with caplog.at_level("DEBUG"), LiveServer(db) as server:
        status, _, raw = server.post(event)

    assert status == 201
    (stored,) = storage.read_session_events(db, "sess_p")
    assert stored["payload"] == {"ssn": REDACTED, "note": REDACTED, "keys": [REDACTED], "plan": "pro"}
    files = b"".join(p.read_bytes() for p in tmp_path.iterdir() if p.is_file())
    for secret in (jwt, aws, "123-45-6789"):
        assert secret.encode() not in files
        assert secret.encode() not in raw
        assert secret not in caplog.text


def test_explicit_redact_keys_override_the_environment(tmp_path, monkeypatch) -> None:
    from test_server import LiveServer

    from diffkitsune import storage

    monkeypatch.setenv("DIFFKITSUNE_REDACT_KEYS", "ssn")
    db = tmp_path / "diffkitsune.db"
    with LiveServer(db, redact_keys=frozenset({"pin"})) as server:
        status, _, _ = server.post({
            "session_id": "sess_k", "session_name": "k", "seq": 0, "step": "s",
            "payload": {"pin": "1234", "ssn": "kept"},
        })

    assert status == 201
    (stored,) = storage.read_session_events(db, "sess_k")
    assert stored["payload"] == {"pin": REDACTED, "ssn": "kept"}
