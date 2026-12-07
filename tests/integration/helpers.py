"""Общие хелперы интеграционных API-тестов: вход через mock Keycloak и подписка."""

from fastapi.testclient import TestClient

from tests.resources.api import (
    ACCESS_TOKEN_COOKIE,
    CODE_KEY,
    LOGIN_CALLBACK_PATH,
    LOGIN_PATH,
    MESSAGE_KEY,
    OAUTH_STATE_COOKIE,
    STATE_KEY,
    SUBSCRIPTION_PATH,
    bearer_headers,
)
from tests.resources.users import TEST_USER_1


def login(client: TestClient, keycloak_mock, user: dict = TEST_USER_1) -> str:
    """Логинит тестового пользователя через mock Keycloak и возвращает access-токен.

    Полный флоу authorization code + PKCE: пользователь создан в моке
    (страница Keycloak), backend обменивает код на токены в callback'е,
    сессия устанавливается в cookie — токен читаем оттуда.
    """
    code = keycloak_mock.add_user_with_code(user["email"], full_name=user["username"])
    client.get(LOGIN_PATH, follow_redirects=False)
    state = client.cookies.get(OAUTH_STATE_COOKIE)
    response = client.get(
        LOGIN_CALLBACK_PATH,
        params={CODE_KEY: code, STATE_KEY: state},
        follow_redirects=False,
    )
    assert response.status_code == 302
    return client.cookies.get(ACCESS_TOKEN_COOKIE)


def subscribe(client: TestClient, keycloak_mock, access_token: str, user: dict = TEST_USER_1) -> str:
    """Оформляет подписку и возвращает новый access-токен с ролью vip_user.

    Роль попадает в JWT снимком при входе, поэтому после назначения vip_user
    нужен повторный логин — как с настоящим Keycloak.
    """
    response = client.post(SUBSCRIPTION_PATH, headers=bearer_headers(access_token))
    assert response.status_code == 200
    assert MESSAGE_KEY in response.json()

    return login(client, keycloak_mock, user)


def vip_token(client: TestClient, keycloak_mock, user: dict = TEST_USER_1) -> str:
    """Логин + подписка: токен с ролью vip_user для доступа к чату."""
    token = login(client, keycloak_mock, user)
    return subscribe(client, keycloak_mock, token, user)
