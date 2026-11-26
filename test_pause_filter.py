"""Пауза в рассылках родителям: ребёнок «Болеет» или абонемент заморожен (25.11.2026)."""
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from test_reliability import bot


def _crm_transport(joins, subs, fail=False):
    def handler(request: httpx.Request) -> httpx.Response:
        if fail:
            return httpx.Response(500, json={})
        if request.url.path.endswith("/joins"):
            return httpx.Response(200, json={"joins": joins})
        if request.url.path.endswith("/userSubscriptions"):
            return httpx.Response(200, json={"subscriptions": subs})
        return httpx.Response(404, json={})
    return httpx.MockTransport(handler)


# IsolatedAsyncioTestCase: на сервере Python 3.9, где asyncio.Lock() в MoyKlassCRM.__init__
# требует текущий event loop — CRM создаём внутри async-теста, как в остальных наборах.
class PauseFilter(unittest.IsolatedAsyncioTestCase):
    async def run_check(self, joins, subs, fail=False, client_state=168442):
        crm = bot.MoyKlassCRM("test-key")
        crm._get_headers = AsyncMock(return_value={"x-access-token": "t"})
        crm._get_client_state_id = AsyncMock(return_value=168442)
        crm.get_user_by_id = AsyncMock(return_value={"id": 7, "clientStateId": client_state})
        real_client = httpx.AsyncClient
        transport = _crm_transport(joins, subs, fail)
        with patch.object(bot.httpx, "AsyncClient",
                          lambda *a, **kw: real_client(transport=transport)):
            return await crm.user_is_mailing_client(7)

    async def test_active_client_gets_messages(self):
        self.assertTrue(await self.run_check([{"userId": 7, "statusId": 2}], []))

    async def test_sick_child_is_skipped(self):
        self.assertFalse(await self.run_check([{"userId": 7, "statusId": 69972}], []))

    async def test_frozen_subscription_is_skipped(self):
        self.assertFalse(await self.run_check([{"userId": 7, "statusId": 2}],
                                              [{"userId": 7, "statusId": 3}]))

    async def test_crm_error_keeps_previous_behaviour(self):
        self.assertTrue(await self.run_check([], [], fail=True))

    async def test_non_client_status_still_skipped(self):
        # Новый статус клиента (например, «Қосымша — не посещает») ≠ «Клиент» → рассылок нет.
        self.assertFalse(await self.run_check([{"userId": 7, "statusId": 2}], [], client_state=999))


if __name__ == "__main__":
    unittest.main()
