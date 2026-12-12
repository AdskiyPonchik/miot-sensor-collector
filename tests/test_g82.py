"""Unit tests of G82Proc (Siemens): token check and raw-only parsing. No database needed."""

from datetime import UTC, datetime

import pytest
from fastapi import Request

from miot_collector.proc.base import ParseError, RawMessage
from miot_collector.proc.g82 import G82Proc

TOKEN = "s3cret-token"


def proc(token: str | None = TOKEN) -> G82Proc:
    # Neither the token check nor parse() touches the database or the hub.
    return G82Proc(repo=None, hub=None, token=token)  # type: ignore[arg-type]


def request(*headers: tuple[str, str]) -> Request:
    raw = [(name.lower().encode(), value.encode()) for name, value in headers]
    return Request({"type": "http", "method": "POST", "headers": raw})


def message(body: bytes) -> RawMessage:
    return RawMessage(
        source="http", path="/api/v1/ingest/g82", body=body, received_at=datetime.now(UTC)
    )


def test_right_token_is_accepted() -> None:
    assert proc().authorized(request(("Authorization", f"Bearer {TOKEN}")))
    assert proc().authorized(request(("Authorization", f"bearer  {TOKEN}")))


@pytest.mark.parametrize(
    "headers",
    [
        (),
        (("Authorization", ""),),
        (("Authorization", "Bearer"),),
        (("Authorization", "Bearer wrong"),),
        (("Authorization", f"Bearer {TOKEN}x"),),
        (("Authorization", f"Basic {TOKEN}"),),
        (("Authorization", TOKEN),),
        (("X-Token", TOKEN),),
    ],
)
def test_missing_or_wrong_token_is_rejected(headers: tuple[tuple[str, str], ...]) -> None:
    assert not proc().authorized(request(*headers))


@pytest.mark.parametrize("token", [None, ""])
def test_without_configured_token_everything_is_rejected(token: str | None) -> None:
    g82 = proc(token)

    assert not g82.authorized(request(("Authorization", "Bearer ")))
    assert not g82.authorized(request(("Authorization", "Bearer None")))


@pytest.mark.parametrize("body", [b'{"any": "object"}', b"[1, 2, 3]", b'"text"', b"null"])
def test_any_json_stays_pending(body: bytes) -> None:
    assert proc().parse(message(body)) is None


@pytest.mark.parametrize("body", [b"", b"{oops", b"<xml/>", b'{"x": NaN}'])
def test_not_json_fails(body: bytes) -> None:
    with pytest.raises(ParseError, match="not valid JSON"):
        proc().parse(message(body))
