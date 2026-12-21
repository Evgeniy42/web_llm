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

# Значимые роли документа: базовая ROLE_USER исключена — она есть в каждом
# JWT, и привязка документа к ней (переключатель bind_to_roles сохранял все
# роли токена) превращала ограничение доступа в иллюзию (ревью MR-2, п.1).
DOC_ROLES = frozenset(ALL_ROLES - {ROLE_USER})


def significant_roles(roles: frozenset[str]) -> frozenset[str]:
    """Оставляет только значимые роли документа (без базовой user).

    Применяется при привязке вложения к ролям JWT: пересечение с DOC_ROLES,
    иначе документ с фактическим ограничением оставался доступен любому.
    """
    return frozenset(roles) & DOC_ROLES


def roles_grant_access(allowed_roles: frozenset[str], user_roles: frozenset[str]) -> bool:
    """Единый RBAC-предикат документа: пустое множество ролей = публичный
    документ, открытый любой роли; иначе доступ только по пересечению ролей.

    Один предикат для поиска (ChunkEntity.is_accessible) и скачивания
    (FileEntity.is_accessible), чтобы проверки не разъезжались (ревью MR-2, п.1).
    """
    return not allowed_roles or bool(allowed_roles & user_roles)
