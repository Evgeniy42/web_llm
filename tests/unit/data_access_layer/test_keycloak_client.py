"""Unit-тесты HTTP-клиента Keycloak (ревью MR-2, п.6: сетевые сбои logout)."""

from unittest.mock import AsyncMock

import httpx
import pytest

from app.application_layer.contracts.client_contracts.keycloak_protocol import KeycloakError
from app.data_access_layer.clients.keycloak_client import KeycloakClient


def _make_client() -> KeycloakClient:
    client = KeycloakClient(
        base_url="http://keycloak.test",
        realm="web-llm",
        client_id="web-llm-backend",
        client_secret="secret",
    )
    client._client = AsyncMock()  # сети в тестах нет — подменяем HTTP-клиент
    return client


class TestLogout:
    async def test_network_error_wrapped_into_keycloak_error(self):
        """Тайм-аут/обрыв соединения -> KeycloakError, а не сырой httpx-исключение.

        Роутер выхода ловит KeycloakError и в любом случае очищает cookies;
        сырой httpx.ConnectError прошёл бы мимо и оставил бы сессию живой.
        """
        client = _make_client()
        client._client.post.side_effect = httpx.ConnectError("соединение оборвано")

        with pytest.raises(KeycloakError, match="Keycloak недоступен"):
            await client.logout("refresh-token")

    async def test_timeout_wrapped_into_keycloak_error(self):
        client = _make_client()
        client._client.post.side_effect = httpx.TimeoutException("тайм-аут")

        with pytest.raises(KeycloakError, match="Keycloak недоступен"):
            await client.logout("refresh-token")

    async def test_successful_logout_passes_through(self):
        client = _make_client()
        response = httpx.Response(status_code=204, request=httpx.Request("POST", "http://x"))
        client._client.post.return_value = response

        await client.logout("refresh-token")  # не поднимает исключений
