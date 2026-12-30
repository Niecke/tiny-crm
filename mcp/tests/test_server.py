"""The tools against a mock tinyCRM, called directly and through an in-process MCP client."""

import json
from collections.abc import Iterator
from typing import Any

import httpx2
import pytest
from mcp import Client

from tinycrm_mcp import server
from tinycrm_mcp.server import TinyCrmError, main

TOKEN = "tc_live_secret"


class Mock:
    def __init__(self) -> None:
        self.requests: list[httpx2.Request] = []
        self.status = 200
        self.body: Any = {"ok": True}

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        return httpx2.Response(self.status, json=self.body)


@pytest.fixture
def mock() -> Iterator[Mock]:
    mock = Mock()
    server.configure("https://crm.test/api/", TOKEN, httpx2.MockTransport(mock))
    yield mock
    server._client = None


async def test_search_sends_the_query_with_the_token(mock: Mock) -> None:
    mock.body = {"q": "acme", "hits": []}

    assert await server.tinycrm_search("acme", limit=3) == {"q": "acme", "hits": []}

    [request] = mock.requests
    assert request.method == "GET"
    assert request.url.path == "/api/v1/agent/search"
    assert dict(request.url.params) == {"q": "acme", "limit": "3"}
    assert request.headers["authorization"] == f"Bearer {TOKEN}"


@pytest.mark.parametrize(
    ("call", "path"),
    [
        (lambda: server.tinycrm_get_contact("c1"), "/api/v1/agent/contacts/c1"),
        (lambda: server.tinycrm_get_organization("o1"), "/api/v1/agent/organizations/o1"),
        (lambda: server.tinycrm_get_pipeline(), "/api/v1/agent/deals/open"),
        (lambda: server.tinycrm_get_deal("d1"), "/api/v1/agent/deals/d1"),
        (lambda: server.tinycrm_get_today_tasks(), "/api/v1/agent/tasks/today"),
        (
            lambda: server.tinycrm_list_sequence_templates(),
            "/api/v1/agent/sequence-templates",
        ),
    ],
)
async def test_each_tool_reads_its_endpoint(mock: Mock, call: Any, path: str) -> None:
    assert await call() == {"ok": True}
    assert [r.url.path for r in mock.requests] == [path]
    assert mock.requests[0].headers["authorization"] == f"Bearer {TOKEN}"


async def test_a_401_says_the_token_is_bad(mock: Mock) -> None:
    mock.status = 401
    with pytest.raises(TinyCrmError, match="token invalid or revoked"):
        await server.tinycrm_get_pipeline()


async def test_a_404_says_not_found(mock: Mock) -> None:
    mock.status = 404
    with pytest.raises(TinyCrmError, match="not found"):
        await server.tinycrm_get_contact("nope")


async def test_other_errors_carry_status_and_detail(mock: Mock) -> None:
    mock.status = 422
    mock.body = {"detail": "Type at least 2 characters to search for"}
    with pytest.raises(TinyCrmError, match="422: Type at least 2 characters"):
        await server.tinycrm_search("a")


async def test_an_unreachable_server_is_a_tool_error() -> None:
    def refuse(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("refused")

    server.configure("https://crm.test", TOKEN, httpx2.MockTransport(refuse))
    try:
        with pytest.raises(TinyCrmError, match="could not reach tinyCRM: ConnectError"):
            await server.tinycrm_get_pipeline()
    finally:
        server._client = None


async def test_the_server_lists_its_sixteen_tools(mock: Mock) -> None:
    async with Client(server.server) as client:
        tools = {t.name: t for t in (await client.list_tools()).tools}

    assert set(tools) == {
        "tinycrm_search",
        "tinycrm_get_contact",
        "tinycrm_get_organization",
        "tinycrm_get_pipeline",
        "tinycrm_get_deal",
        "tinycrm_get_today_tasks",
        "tinycrm_list_sequence_templates",
        "tinycrm_propose_contact_creation",
        "tinycrm_propose_contact_update",
        "tinycrm_propose_project_creation",
        "tinycrm_propose_project_update",
        "tinycrm_propose_deal_update",
        "tinycrm_propose_task_creation",
        "tinycrm_propose_interaction_log",
        "tinycrm_propose_lead_candidate_creation",
        "tinycrm_propose_sequence_enrollment",
    }
    assert tools["tinycrm_search"].input_schema["required"] == ["query"]
    assert all(t.description for t in tools.values())


async def test_a_tool_called_over_mcp_returns_the_body(mock: Mock) -> None:
    mock.body = {"deals": [], "totals": {}}
    async with Client(server.server) as client:
        result = await client.call_tool("tinycrm_get_pipeline", {})

    assert not result.is_error
    assert json.loads(result.content[0].text) == {"deals": [], "totals": {}}  # type: ignore[union-attr]


async def test_a_failure_over_mcp_is_a_tool_error(mock: Mock) -> None:
    mock.status = 401
    async with Client(server.server) as client:
        result = await client.call_tool("tinycrm_get_pipeline", {})

    assert result.is_error
    assert "token invalid or revoked" in result.content[0].text  # type: ignore[union-attr]


def test_main_needs_a_url_and_a_tc_live_token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TINYCRM_URL", raising=False)
    monkeypatch.setenv("TINYCRM_API_TOKEN", TOKEN)
    with pytest.raises(SystemExit, match="TINYCRM_URL"):
        main()

    monkeypatch.setenv("TINYCRM_URL", "http://localhost:8000")
    monkeypatch.setenv("TINYCRM_API_TOKEN", "eyJ-a-session-jwt")
    with pytest.raises(SystemExit, match="tc_live_"):
        main()


# --- Proposals (#321) --------------------------------------------------------

PROPOSAL = "/api/v1/agent/proposals"


def sent(mock: Mock) -> dict[str, Any]:
    [request] = mock.requests
    assert request.method == "POST"
    assert request.url.path == PROPOSAL
    assert request.headers["authorization"] == f"Bearer {TOKEN}"
    body: dict[str, Any] = json.loads(request.content)
    return body


async def test_a_contact_creation_leaves_out_what_was_not_given(mock: Mock) -> None:
    mock.status = 201
    mock.body = {"id": "p1", "status": "pending", "entity_id": "e1"}

    result = await server.tinycrm_propose_contact_creation(
        "Maria Huber", "Met at the meetup", email="maria@example.com"
    )

    assert result["id"] == "p1"
    assert result["entity_id"] == "e1"
    assert result["status"] == "pending"
    assert "Approvals" in result["hint"]
    assert sent(mock) == {
        "entity_type": "contact",
        "action": "create",
        "payload": {"name": "Maria Huber", "email": "maria@example.com"},
        "reason": "Met at the meetup",
    }


@pytest.mark.parametrize(
    ("call", "expected"),
    [
        (
            lambda: server.tinycrm_propose_contact_update("c1", {"job_title": "CTO"}, "New role"),
            {
                "entity_type": "contact",
                "action": "update",
                "target_id": "c1",
                "payload": {"job_title": "CTO"},
                "reason": "New role",
            },
        ),
        (
            lambda: server.tinycrm_propose_deal_update("d1", {"stage": "won"}, "Signed"),
            {
                "entity_type": "deal",
                "action": "update",
                "target_id": "d1",
                "payload": {"stage": "won"},
                "reason": "Signed",
            },
        ),
        (
            lambda: server.tinycrm_propose_task_creation(
                "Call Maria", "Follow up", due_date="2026-12-01", priority=2
            ),
            {
                "entity_type": "task",
                "action": "create",
                "payload": {"title": "Call Maria", "due_date": "2026-12-01", "priority": 2},
                "reason": "Follow up",
            },
        ),
        (
            lambda: server.tinycrm_propose_interaction_log(
                "Kickoff", "2026-11-10T10:00:00Z", "From the calendar", contact_ids=["c1"]
            ),
            {
                "entity_type": "interaction",
                "action": "create",
                "payload": {
                    "subject": "Kickoff",
                    "occurred_at": "2026-11-10T10:00:00Z",
                    "kind": "note",
                    "contact_ids": ["c1"],
                },
                "reason": "From the calendar",
            },
        ),
        (
            lambda: server.tinycrm_propose_interaction_log(
                "Outreach",
                "2026-11-10T10:00:00Z",
                "Sent the letter",
                kind="letter",
                contact_ids=["c1"],
                follow_up_days=10,
            ),
            {
                "entity_type": "interaction",
                "action": "create",
                "payload": {
                    "subject": "Outreach",
                    "occurred_at": "2026-11-10T10:00:00Z",
                    "kind": "letter",
                    "contact_ids": ["c1"],
                    "follow_up_days": 10,
                },
                "reason": "Sent the letter",
            },
        ),
        (
            lambda: server.tinycrm_propose_interaction_log(
                "Outreach",
                "2026-11-10T10:00:00Z",
                "Sent the letter",
                kind="letter",
                deal_ids=["d1"],
                sequence_template_id="t1",
            ),
            {
                "entity_type": "interaction",
                "action": "create",
                "payload": {
                    "subject": "Outreach",
                    "occurred_at": "2026-11-10T10:00:00Z",
                    "kind": "letter",
                    "deal_ids": ["d1"],
                    "sequence_template_id": "t1",
                },
                "reason": "Sent the letter",
            },
        ),
        (
            lambda: server.tinycrm_propose_project_creation(
                "Lumios beta", "2026-12-01", "New work", deal_id="d1", contact_ids=["c1"]
            ),
            {
                "entity_type": "project",
                "action": "create",
                "payload": {
                    "name": "Lumios beta",
                    "start_date": "2026-12-01",
                    "deal_id": "d1",
                    "contact_ids": ["c1"],
                },
                "reason": "New work",
            },
        ),
        (
            lambda: server.tinycrm_propose_project_update(
                "pr1", {"end_date": "2027-01-31"}, "Extended"
            ),
            {
                "entity_type": "project",
                "action": "update",
                "target_id": "pr1",
                "payload": {"end_date": "2027-01-31"},
                "reason": "Extended",
            },
        ),
        (
            lambda: server.tinycrm_propose_task_creation("Ship", "Next step", project_id="pr1"),
            {
                "entity_type": "task",
                "action": "create",
                "payload": {"title": "Ship", "project_ids": ["pr1"]},
                "reason": "Next step",
            },
        ),
        (
            lambda: server.tinycrm_propose_interaction_log(
                "Sync", "2026-11-10T10:00:00Z", "Notes", project_ids=["pr1"]
            ),
            {
                "entity_type": "interaction",
                "action": "create",
                "payload": {
                    "subject": "Sync",
                    "occurred_at": "2026-11-10T10:00:00Z",
                    "kind": "note",
                    "project_ids": ["pr1"],
                },
                "reason": "Notes",
            },
        ),
        (
            lambda: server.tinycrm_propose_sequence_enrollment("t1", "d1", "Warm lead"),
            {
                "entity_type": "sequence_enrollment",
                "action": "create",
                "payload": {"sequence_template_id": "t1", "deal_id": "d1"},
                "reason": "Warm lead",
            },
        ),
        (
            lambda: server.tinycrm_propose_lead_candidate_creation(
                "Foo GmbH", "WKO Firmen A-Z", "2026-12-01", "Found by research", city="Graz"
            ),
            {
                "entity_type": "lead_candidate",
                "action": "create",
                "payload": {
                    "company_name": "Foo GmbH",
                    "source": "WKO Firmen A-Z",
                    "collected_on": "2026-12-01",
                    "city": "Graz",
                },
                "reason": "Found by research",
            },
        ),
    ],
)
async def test_each_propose_tool_posts_its_body(mock: Mock, call: Any, expected: Any) -> None:
    mock.status = 201
    mock.body = {"id": "p1", "status": "pending"}
    await call()
    assert sent(mock) == expected


async def test_a_403_says_the_token_may_not_propose(mock: Mock) -> None:
    mock.status = 403
    mock.body = {"detail": "This token may not propose changes"}
    with pytest.raises(TinyCrmError, match="Allow proposing changes"):
        await server.tinycrm_propose_task_creation("x", "y")


async def test_a_409_for_a_lead_carries_the_reason(mock: Mock) -> None:
    mock.status = 409
    mock.body = {"detail": "This company is on the block list"}
    with pytest.raises(TinyCrmError, match="answered 409: This company is on the block list"):
        await server.tinycrm_propose_lead_candidate_creation("Foo GmbH", "WKO", "2026-12-01", "why")


async def test_the_lead_tool_requires_source_and_date(mock: Mock) -> None:
    async with Client(server.server) as client:
        tools = {t.name: t for t in (await client.list_tools()).tools}

    required = tools["tinycrm_propose_lead_candidate_creation"].input_schema["required"]
    assert {"company_name", "source", "collected_on", "reason"} <= set(required)


async def test_a_422_carries_the_reason_it_was_refused(mock: Mock) -> None:
    mock.status = 422
    mock.body = {"detail": "An update needs at least one field"}
    with pytest.raises(TinyCrmError, match="invalid proposal: An update needs at least one"):
        await server.tinycrm_propose_contact_update("c1", {}, "why")


async def test_a_422_for_a_create_without_a_link_names_the_links(mock: Mock) -> None:
    mock.status = 422
    mock.body = {
        "detail": [
            {
                "type": "missing_link",
                "loc": ["payload"],
                "msg": "A task proposal needs at least one of contact_id, deal_id, interaction_id",
                "input": None,
            }
        ]
    }
    with pytest.raises(TinyCrmError, match="needs at least one of contact_id, deal_id"):
        await server.tinycrm_propose_task_creation("Follow up", "why")


async def test_a_proposal_over_mcp_returns_the_id(mock: Mock) -> None:
    mock.status = 201
    mock.body = {"id": "p9", "status": "pending"}
    async with Client(server.server) as client:
        result = await client.call_tool(
            "tinycrm_propose_task_creation", {"title": "Call", "reason": "Follow up"}
        )
    assert not result.is_error
    assert json.loads(result.content[0].text)["id"] == "p9"  # type: ignore[union-attr]
