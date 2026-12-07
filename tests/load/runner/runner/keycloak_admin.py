"""Управление load-окружением Keycloak: пользователи и выдача токенов.

Приложение создаёт локальный профиль только при браузерном входе (callback),
поэтому для прямых вызовов API тест заводит пользователей через admin API
и сидирует локальный профиль в Postgres напрямую (см. seed_local_profile).
"""

import logging

import httpx

from runner.config import RunnerConfig

logger = logging.getLogger(__name__)


class KeycloakAdmin:
    def __init__(self, config: RunnerConfig) -> None:
        self._config = config
        self._client = httpx.Client(base_url=config.keycloak_url, timeout=30.0)

    def close(self) -> None:
        self._client.close()

    def _admin_token(self) -> str:
        response = self._client.post(
            "/realms/master/protocol/openid-connect/token",
            data={
                "grant_type": "password",
                "client_id": "admin-cli",
                "username": self._config.keycloak_admin,
                "password": self._config.keycloak_admin_password,
            },
        )
        response.raise_for_status()
        return response.json()["access_token"]

    def _admin_headers(self) -> dict:
        return {"Authorization": f"Bearer {self._admin_token()}"}

    def _admin_url(self, path: str) -> str:
        return f"/admin/realms/{self._config.keycloak_realm}{path}"

    def enable_direct_grant(self) -> None:
        """Включает Resource Owner Password Credentials у backend-клиента.

        В realm'е direct grant выключен (вход только через браузер + PKCE);
        load-тест ходит без браузера, поэтому включаем grant в load-окружении.
        """
        headers = self._admin_headers()
        response = self._client.get(
            self._admin_url("/clients"), params={"clientId": self._config.keycloak_client_id}, headers=headers
        )
        response.raise_for_status()
        clients = response.json()
        assert clients, f"Клиент {self._config.keycloak_client_id} не найден в realm'е"
        client = clients[0]
        if client.get("directAccessGrantsEnabled"):
            logger.info("Direct grant у клиента %s уже включён", self._config.keycloak_client_id)
            return
        client["directAccessGrantsEnabled"] = True
        response = self._client.put(self._admin_url(f"/clients/{client['id']}"), json=client, headers=headers)
        response.raise_for_status()
        logger.info("Direct grant включён у клиента %s", self._config.keycloak_client_id)

    def ensure_user(self, username: str, password: str, role_names: list[str]) -> tuple[str, str]:
        """Создаёт пользователя (если его нет) с паролем и realm-ролями.

        Realm настроен с registrationEmailAsUsername=True: username всегда
        заменяется email'ом, поэтому ищем по email и логинимся тоже по нему.
        Идемпотентно: повторный вызов находит существующего пользователя.

        Returns:
            (keycloak_id (sub), username для логина — то есть email).
        """
        email = f"{username}@load.test"
        headers = self._admin_headers()
        response = self._client.get(self._admin_url("/users"), params={"email": email}, headers=headers)
        response.raise_for_status()
        users = response.json()

        if not users:
            response = self._client.post(
                self._admin_url("/users"),
                json={
                    "username": email,
                    "enabled": True,
                    "emailVerified": True,
                    "email": email,
                    # Keycloak 24+ (declarative user profile) требует firstName/lastName:
                    # без них password grant падает с "Account is not fully set up"
                    "firstName": username,
                    "lastName": "load",
                    "credentials": [
                        {"type": "password", "value": password, "temporary": False},
                    ],
                },
                headers=headers,
            )
            if response.status_code != 201:
                raise RuntimeError(f"Не удалось создать пользователя {username}: {response.text}")
            user_id = response.headers["Location"].rsplit("/", 1)[-1]
            logger.info("Создан пользователь %s (%s)", username, email)
        else:
            user_id = users[0]["id"]

        # Дополняем профиль существующих пользователей (идемпотентный partial update):
        # чинит пользователей, созданных без firstName/lastName
        response = self._client.put(
            self._admin_url(f"/users/{user_id}"),
            json={"firstName": username, "lastName": "load", "email": email, "enabled": True},
            headers=headers,
        )
        response.raise_for_status()

        # Пароль выставляем идемпотентно через reset-password: создание
        # пользователя с credentials иногда оставляет его без пароля
        # (Keycloak: "Account is not fully set up" при попытке входа).
        response = self._client.put(
            self._admin_url(f"/users/{user_id}/reset-password"),
            json={"type": "password", "value": password, "temporary": False},
            headers=headers,
        )
        response.raise_for_status()

        # Назначаем роли идемпотентно: добавление уже назначенной роли безопасно
        roles = []
        for name in role_names:
            response = self._client.get(self._admin_url(f"/roles/{name}"), headers=headers)
            response.raise_for_status()
            role = response.json()
            roles.append({"id": role["id"], "name": role["name"]})
        response = self._client.post(
            self._admin_url(f"/users/{user_id}/role-mappings/realm"), json=roles, headers=headers
        )
        response.raise_for_status()

        response = self._client.get(self._admin_url(f"/users/{user_id}"), headers=headers)
        response.raise_for_status()
        user = response.json()
        return user["id"], user["username"]

    def direct_token(self, username: str, password: str) -> str:
        """Токен доступа через direct grant (grant_type=password)."""
        response = self._client.post(
            f"/realms/{self._config.keycloak_realm}/protocol/openid-connect/token",
            data={
                "grant_type": "password",
                "client_id": self._config.keycloak_client_id,
                "client_secret": self._config.keycloak_client_secret,
                "username": username,
                "password": password,
            },
        )
        response.raise_for_status()
        return response.json()["access_token"]

    def userinfo_sub(self, token: str) -> str:
        response = self._client.get(
            f"/realms/{self._config.keycloak_realm}/protocol/openid-connect/userinfo",
            headers={"Authorization": f"Bearer {token}"},
        )
        response.raise_for_status()
        return response.json()["sub"]


def seed_local_profile(db_dsn: str, username: str, email: str, keycloak_id: str) -> None:
    """Сидирует локальный профиль в Postgres приложения.

    /api/v1/chat/* сопоставляет JWT (sub) с локальным профилем; при прямых
    вызовах без браузерного входа профиля нет — тест создаёт его сам.
    """
    import psycopg

    with psycopg.connect(db_dsn) as conn:
        conn.execute(
            'INSERT INTO "user" (username, email, keycloak_id) VALUES (%s, %s, %s) '
            "ON CONFLICT (keycloak_id) DO NOTHING",
            (username, email, keycloak_id),
        )
        conn.commit()
    logger.info("Локальный профиль %s (%s) есть в Postgres", username, keycloak_id)
