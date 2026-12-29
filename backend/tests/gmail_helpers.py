"""What the mail filing and mail reading tests share: run the reading, read
what it filed."""

from typing import Any

from httpx2 import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.gmail_sync import sync_all_mail
from tests.conftest import Account, create_resource
from tests.fake_google import FakeGmail, FakeGoogle, connect

ANNA = "anna@acme.example"

Sessions = async_sessionmaker[AsyncSession]


class Mailbox:
    """Alice with mail reading on, and the fake Gmail behind it."""

    def __init__(
        self,
        client: AsyncClient,
        account: Account,
        google: FakeGoogle,
        gmail: FakeGmail,
        sessions: Sessions,
    ) -> None:
        self.client = client
        self.account = account
        self.google = google
        self.gmail = gmail
        self.sessions = sessions

    async def run(self) -> tuple[int, int]:
        return await sync_all_mail(self.sessions, self.google, self.gmail)

    async def turn_on(self) -> None:
        """Connect with mail, and do the run that only takes the cursor."""
        assert (await connect(self.client, self.account, mail=True)).endswith("=connected")
        assert await self.run() == (1, 0)

    async def contact(self, name: str = "Anna", **fields: str) -> dict[str, Any]:
        fields.setdefault("email", ANNA)
        return await create_resource(
            self.client, self.account, "/contacts/", {"name": name, **fields}
        )

    async def filed(self, account: Account | None = None) -> list[dict[str, Any]]:
        response = await self.client.get(
            "/interactions/", headers=(account or self.account).headers
        )
        assert response.status_code == 200, response.text
        items: list[dict[str, Any]] = response.json()["items"]
        return items

    async def status(self) -> dict[str, Any]:
        response = await self.client.get("/google/status", headers=self.account.headers)
        assert response.status_code == 200, response.text
        mail: dict[str, Any] = response.json()["mail"]
        return mail
