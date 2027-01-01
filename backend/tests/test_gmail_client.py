"""The Gmail client (app/gmail_client.py) against a mocked transport."""

import base64
import json
import logging

import httpx2
import pytest

from app.gmail_client import HistoryExpired, HttpGmailClient, Pacer, SendUncertain
from app.google_client import GoogleApiError, GoogleUnreached
from app.logging_config import configure_logging


def _client(handler: httpx2.MockTransport, pacer: Pacer | None = None) -> HttpGmailClient:
    return HttpGmailClient(transport=handler, backoff_seconds=0, pacer=pacer)


def _error(status: int, reason: str) -> httpx2.Response:
    return httpx2.Response(
        status,
        json={
            "error": {
                "code": status,
                "message": "anna@acme.example must not be echoed",
                "errors": [{"reason": reason}],
                "details": [{"reason": "SOMETHING_ELSE"}],
            }
        },
    )


async def test_history_is_read_over_every_page() -> None:
    seen: list[httpx2.QueryParams] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request.url.params)
        assert request.url.path == "/gmail/v1/users/me/history"
        assert request.headers["Authorization"] == "Bearer access"
        if "pageToken" not in request.url.params:
            added = [{"message": {"id": "a"}}, {"message": {"id": "b"}}]
            return httpx2.Response(
                200,
                json={
                    "history": [{"messagesAdded": added}],
                    "nextPageToken": "2",
                    "historyId": "8",
                },
            )
        return httpx2.Response(
            200,
            json={"history": [{"messagesAdded": [{"message": {"id": "a"}}]}], "historyId": "9"},
        )

    added = await _client(httpx2.MockTransport(handler)).added_since("access", "5")

    assert (added.message_ids, added.history_id) == (["a", "b"], "9")
    assert seen[0]["startHistoryId"] == "5"
    assert seen[0]["historyTypes"] == "messageAdded"
    assert seen[1]["pageToken"] == "2"


async def test_a_history_404_is_an_expired_cursor() -> None:
    client = _client(httpx2.MockTransport(lambda r: _error(404, "notFound")))

    with pytest.raises(HistoryExpired):
        await client.added_since("access", "5")


async def test_a_search_reads_every_page_outside_spam_and_trash() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        params = request.url.params
        assert (params["q"], params["includeSpamTrash"]) == ("after:1", "false")
        assert params["maxResults"] == "500"
        if "pageToken" not in params:
            return httpx2.Response(200, json={"messages": [{"id": "a"}], "nextPageToken": "2"})
        return httpx2.Response(200, json={"messages": [{"id": "b"}]})

    assert await _client(httpx2.MockTransport(handler)).search("access", "after:1") == ["a", "b"]


async def test_the_profile_and_the_send_as_addresses() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/profile"):
            return httpx2.Response(200, json={"historyId": "12"})
        assert request.url.path.endswith("/settings/sendAs")
        return httpx2.Response(
            200, json={"sendAs": [{"sendAsEmail": "a@x.example"}, {"sendAsEmail": "b@x.example"}]}
        )

    client = _client(httpx2.MockTransport(handler))

    assert await client.profile_history_id("access") == "12"
    assert await client.own_addresses("access") == ["a@x.example", "b@x.example"]


async def test_a_search_puts_no_address_in_the_logs(caplog: pytest.LogCaptureFixture) -> None:
    configure_logging()
    # Applying the config replaced the root handlers, the capturing one included.
    logging.getLogger().addHandler(caplog.handler)
    transport = httpx2.MockTransport(lambda r: httpx2.Response(200, json={}))
    try:
        await _client(transport).search("access", "from:maria@example.com")
    finally:
        logging.getLogger().removeHandler(caplog.handler)

    assert "maria" not in caplog.text


@pytest.mark.parametrize("method", ["headers", "message"])
async def test_a_message_deleted_meanwhile_is_none(method: str) -> None:
    client = _client(httpx2.MockTransport(lambda r: _error(404, "notFound")))

    assert await getattr(client, method)("access", "m1") is None


async def test_headers_and_the_whole_message_ask_for_their_format() -> None:
    formats: list[str] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        formats.append(request.url.params["format"])
        return httpx2.Response(200, json={"id": "m1"})

    client = _client(httpx2.MockTransport(handler))
    await client.headers("access", "m1")
    await client.message("access", "m1")

    assert formats == ["metadata", "full"]


@pytest.mark.parametrize("reason", ["userRateLimitExceeded", "rateLimitExceeded"])
async def test_a_403_for_the_rate_limit_is_retried(reason: str) -> None:
    answers = [_error(403, reason), httpx2.Response(200, json={"historyId": "1"})]

    client = _client(httpx2.MockTransport(lambda r: answers.pop(0)))

    assert await client.profile_history_id("access") == "1"
    assert answers == []


async def test_any_other_403_is_not_retried_and_names_no_data() -> None:
    calls = 0

    def handler(request: httpx2.Request) -> httpx2.Response:
        nonlocal calls
        calls += 1
        return _error(403, "forbidden")

    with pytest.raises(GoogleApiError) as raised:
        await _client(httpx2.MockTransport(handler)).search("access", "from:anna@acme.example")

    assert calls == 1
    assert "messages.list" in str(raised.value)
    assert "anna" not in str(raised.value)


async def test_the_pacer_keeps_a_minute_under_the_limit() -> None:
    now = 0.0
    slept: list[float] = []

    async def sleep(seconds: float) -> None:
        nonlocal now
        slept.append(seconds)
        now += seconds

    pacer = Pacer(limit=100, clock=lambda: now, sleep=sleep)
    await pacer.spend(60)
    now = 10.0
    await pacer.spend(40)
    assert slept == []

    await pacer.spend(20)

    # Until the first 60 units are a minute old.
    assert slept == [50.0]
    assert now == 60.0


async def test_every_call_is_paced_by_its_cost() -> None:
    spent: list[int] = []

    class Counting(Pacer):
        async def spend(self, cost: int) -> None:
            spent.append(cost)

    client = _client(
        httpx2.MockTransport(lambda r: httpx2.Response(200, json={"historyId": "1"})),
        pacer=Counting(),
    )
    await client.profile_history_id("access")
    await client.added_since("access", "1")
    await client.search("access", "after:1")
    await client.headers("access", "m1")
    await client.message("access", "m1")

    assert spent == [1, 2, 5, 20, 60]


async def test_an_attachment_is_its_data_and_none_once_gone() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/messages/m1/attachments/a1"):
            return httpx2.Response(200, json={"size": 2, "data": "aGk"})
        return httpx2.Response(404)

    client = _client(httpx2.MockTransport(handler))
    assert await client.attachment("t", "m1", "a1") == "aGk"
    assert await client.attachment("t", "m1", "a2") is None


async def test_a_message_too_deep_to_decode_is_none() -> None:
    depth = 200_000
    content = '{"parts":[' * depth + "{}" + "]}" * depth

    client = _client(httpx2.MockTransport(lambda _: httpx2.Response(200, text=content)))
    assert await client.message("t", "m1") is None


# --- Sending (#625) ------------------------------------------------------------------

RAW = b"To: anna@acme.example\r\n\r\nGr\xc3\xbc\xc3\x9fe?>"


async def test_send_posts_the_message_base64url_encoded_and_paces_it() -> None:
    spent: list[int] = []

    class Counting(Pacer):
        async def spend(self, cost: int) -> None:
            spent.append(cost)

    def handler(request: httpx2.Request) -> httpx2.Response:
        assert request.method == "POST"
        assert request.url.path == "/gmail/v1/users/me/messages/send"
        assert base64.urlsafe_b64decode(json.loads(request.content)["raw"]) == RAW
        return httpx2.Response(200, json={"id": "m7"})

    client = _client(httpx2.MockTransport(handler), pacer=Counting())

    assert await client.send("access", RAW) == "m7"
    assert spent == [100]


async def test_a_429_to_a_send_is_retried() -> None:
    answers = [_error(429, "rateLimitExceeded"), httpx2.Response(200, json={"id": "m7"})]
    client = _client(httpx2.MockTransport(lambda r: answers.pop(0)))

    assert await client.send("access", RAW) == "m7"
    assert answers == []


@pytest.mark.parametrize(
    "outcome",
    [
        httpx2.Response(503),
        httpx2.ReadTimeout("anna@acme.example"),
        httpx2.Response(200, json={}),
        httpx2.Response(200, text="<html>"),
    ],
    ids=["503", "no answer", "no id", "unreadable"],
)
async def test_an_unknown_outcome_goes_out_once_and_is_uncertain(
    outcome: httpx2.Response | Exception,
) -> None:
    calls = 0

    def handler(request: httpx2.Request) -> httpx2.Response:
        nonlocal calls
        calls += 1
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    with pytest.raises(SendUncertain) as raised:
        await _client(httpx2.MockTransport(handler)).send("access", RAW)

    assert calls == 1
    assert "anna" not in str(raised.value)


async def test_a_refused_send_is_certain() -> None:
    client = _client(httpx2.MockTransport(lambda r: _error(400, "invalidArgument")))

    with pytest.raises(GoogleApiError) as raised:
        await client.send("access", RAW)

    assert "anna" not in str(raised.value)


async def test_a_send_that_never_connected_is_certain() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("no route")

    with pytest.raises(GoogleUnreached):
        await _client(httpx2.MockTransport(handler)).send("access", RAW)
