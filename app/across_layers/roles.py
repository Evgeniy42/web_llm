"""Realm-роли Keycloak, определяющие доступ в модели RBAC.

Роли хранятся и назначаются только в Keycloak; backend читает их из JWT
(`realm_access.roles`) и на их основе разрешает или запрещает операции.
"""

# Обычный пользователь без подписки: доступ к чату запрещён
ROLE_USER = "user"
# Пользователь с подпиской: полный доступ к чату
ROLE_VIP_USER = "vip_user"
# Администратор: полный доступ ко всем операциям
ROLE_ADMIN = "admin"
# Бухгалтер: доступ к документам, разрешённым роли accountant (план, п.3)
ROLE_ACCOUNTANT = "accountant"
# Юрист: доступ к документам, разрешённым роли lawyer (план, п.3)
ROLE_LAWYER = "lawyer"

# Все известные backend'у роли: валидация поля allowed_roles при загрузке
# документов (опечатка в роли = документ никому не доступен).
ALL_ROLES = frozenset({ROLE_USER, ROLE_VIP_USER, ROLE_ADMIN, ROLE_ACCOUNTANT, ROLE_LAWYER})
