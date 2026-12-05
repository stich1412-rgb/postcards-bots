from __future__ import annotations

import asyncio
import json
import time
from decimal import Decimal

import aiohttp


COLLECT_URL = "https://mc.yandex.ru/collect"


class YandexMetricaError(RuntimeError):
    pass


class YandexMetricaClient:
    def __init__(
        self,
        counter_id: int,
        measurement_secret: str,
        session: aiohttp.ClientSession,
        site_url: str,
    ):
        self.counter_id = counter_id
        self.measurement_secret = measurement_secret
        self.session = session
        self.site_url = site_url.rstrip("/")

    async def track_start(self, user_id: int, client_id: str, source: str) -> None:
        await self._track(
            user_id=user_id,
            client_id=client_id,
            source=source,
            page_path="/max-bot/start",
            page_title="Старт MAX-бота",
            goal="bot_start",
        )

    async def track_subscription(
        self, user_id: int, client_id: str, source: str
    ) -> None:
        await self._track(
            user_id=user_id,
            client_id=client_id,
            source=source,
            page_path="/max-bot/subscription-confirmed",
            page_title="Подтверждена обязательная подписка",
            goal="subscription_confirmed",
        )

    async def track_payment(
        self, user_id: int, client_id: str, source: str,
        order_id: str, amount_kopecks: int, generations: int,
    ) -> None:
        await self._track(
            user_id=user_id,
            client_id=client_id,
            source=source,
            page_path="/max-bot/payment-confirmed",
            page_title="Оплата генераций подтверждена",
            goal="payment_max",
            payment={
                "order_id": order_id,
                "generations": generations,
            },
            goal_value=f"{Decimal(amount_kopecks) / 100:.2f}",
        )

    async def _track(
        self,
        *,
        user_id: int,
        client_id: str,
        source: str,
        page_path: str,
        page_title: str,
        goal: str,
        payment: dict[str, str | int] | None = None,
        goal_value: str | None = None,
    ) -> None:
        max_bot_params: dict[str, str | int] = {
            "user_id": str(user_id),
            "source": source,
        }
        if payment:
            max_bot_params.update(payment)
        common = {
            "tid": str(self.counter_id),
            "cid": client_id,
            "ms": self.measurement_secret,
            "et": str(int(time.time())),
            "params": json.dumps(
                {
                    "max_bot": max_bot_params
                },
                ensure_ascii=False,
                separators=(",", ":"),
            ),
        }
        await self._send(
            {
                **common,
                "t": "pageview",
                "dl": f"{self.site_url}{page_path}",
                "dt": page_title,
                "dr": f"{self.site_url}/",
            }
        )
        event = {**common, "t": "event", "ea": goal,
                 "dl": f"{self.site_url}{page_path}"}
        if goal_value is not None:
            event.update({"ev": goal_value, "cu": "RUB"})
        await self._send(event)

    async def _send(self, data: dict[str, str]) -> None:
        for attempt in range(3):
            try:
                async with self.session.post(COLLECT_URL, data=data) as response:
                    body = await response.text()
                    if response.status == 200:
                        return
                    if response.status < 500 and response.status != 429:
                        raise YandexMetricaError(
                            f"Yandex Metrica rejected hit: HTTP {response.status}: {body[:200]}"
                        )
                    error = YandexMetricaError(
                        f"Yandex Metrica temporary error: HTTP {response.status}: {body[:200]}"
                    )
            except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
                error = YandexMetricaError(f"Yandex Metrica request failed: {exc}")
            if attempt == 2:
                raise error
            await asyncio.sleep(0.5 * (2**attempt))
