from typing import Annotated
from urllib.parse import quote

from dishka.integrations.fastapi import DishkaRoute, FromDishka
from fastapi import APIRouter, Form, HTTPException, Response, status

from app.application_layer.contracts.client_contracts.docling_protocol import DoclingError
from app.application_layer.services.chat_service import (
    ChatAttachment,
    ChatNotFoundError,
    ChatService,
)
from app.application_layer.services.user_service import UserNotFoundError, UserService
from app.configuration.settings import Settings
from app.presentation_layer.dependencies.auth import (
    CHAT_ALLOWED_ROLES,
    NO_SUBSCRIPTION_DETAIL,
    CurrentUser,
)
from app.presentation_layer.dto.chat_dto import (
    ChatCreateDTO,
    ChatMessagesResponseDTO,
    ChatRequestDTO,
    ChatResponseDTO,
    ChatSummaryDTO,
    ChatUploadLimitsDTO,
    MessageDTO,
)

router = APIRouter(
    tags=["chat"],
    route_class=DishkaRoute,
)


async def _resolve_user_id(user_service: UserService, keycloak_sub: str) -> int:
    """Сопоставляет sub из JWT (keycloak_id) с локальным профилем.

    Без локального профиля сессия считается невалидной (как в /user/me).
    """
    try:
        profile = await user_service.get_user_by_keycloak_id(keycloak_sub)
    except UserNotFoundError as e:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(e),
        ) from e
    return profile.id


def _check_chat_access(user_roles: frozenset[str]) -> None:
    """Отсекает пользователей без подписки (роли чата — vip_user и admin)."""
    if not user_roles & CHAT_ALLOWED_ROLES:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=NO_SUBSCRIPTION_DETAIL,
        )


@router.post("/send", response_model=ChatResponseDTO, status_code=status.HTTP_200_OK)
async def send_message(
    form: Annotated[ChatRequestDTO, Form()],
    service: FromDishka[ChatService],
    user_service: FromDishka[UserService],
    settings: FromDishka[Settings],
    user: CurrentUser,
):
    """Отправляет сообщение в чат и возвращает ответ модели.

    Доступ по роли (RBAC): чат доступен пользователю с подпиской (vip_user)
    и администратору; роли читаются из JWT в заголовке Authorization.
    Пользователю без подписки отказ возвращается как обычное сообщение чата,
    чтобы фронтенд показал его в диалоге.

    План, п.1: сообщение и ответ записываются в чат на сервере. Если chat_id
    не передан — создаётся новый чат, название — префикс первого сообщения.
    Контекст диалога (полные 10 последних сообщений + сжатая история)
    попадает в запрос к LLM вместе с найденными документами.

    План, п.5 (моментальная индексация): к сообщению можно прикрепить
    несколько файлов (повторяющееся multipart-поле file). Ответ идёт только
    после того, как все файлы сохранены и проиндексированы в векторной БД;
    поиск контекста ограничен чанками вложенных файлов, поэтому содержимое
    файлов в промпт целиком не подставляется и большие файлы не ломают
    запрос. Флаг bind_to_roles привязывает файлы к ролям JWT (иначе
    публичные). Файл, который не конвертируется (в т.ч. без извлекаемого
    текста), отклоняет весь запрос до обращения к LLM: 502.

    Args:
        form: сообщение пользователя, опциональные ID чата, файлы и флаг
            привязки к ролям.
        user: полезная нагрузка валидированного JWT (роли Keycloak).

    Returns:
        Ответ чата: сгенерированный текст и ID чата диалога.
        Без валидного токена — 401.
    """
    if not user.roles & CHAT_ALLOWED_ROLES:
        # Отказ как обычное сообщение чата (без chat_id: чат не создавался)
        return ChatResponseDTO(response=NO_SUBSCRIPTION_DETAIL)

    files = form.file or []
    if len(files) > settings.chat_max_files_per_message:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=f"Слишком много файлов: максимум {settings.chat_max_files_per_message}",
        )
    attachments: list[ChatAttachment] = []
    total_size = 0
    for uploaded in files:
        content = await uploaded.read()
        if len(content) > settings.chat_max_file_size_bytes:
            raise HTTPException(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                detail=(
                    f"Файл '{uploaded.filename or 'без имени'}' слишком большой: "
                    f"максимум {settings.chat_max_file_size_bytes} байт"
                ),
            )
        total_size += len(content)
        if total_size > settings.chat_max_request_size_bytes:
            # Ревью MR-2, п.4: общий лимит запроса согласован с nginx
            # фронтенда — до этой границы отказ идёт с понятной причиной,
            # а не обрывом соединения; суммы лимитов и текущая граница
            # публикуются в GET /chat/limits
            raise HTTPException(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                detail=(
                    f"Суммарный размер вложений превышает лимит запроса: "
                    f"максимум {settings.chat_max_request_size_bytes} байт"
                ),
            )
        attachments.append(
            ChatAttachment(
                filename=uploaded.filename or "document",
                content=content,
                content_type=uploaded.content_type or "application/octet-stream",
            )
        )

    user_id = await _resolve_user_id(user_service, user.sub)
    try:
        response_text, chat = await service.send_message(
            user_id=user_id,
            message=form.message,
            chat_id=form.chat_id,
            roles=user.roles,
            attachments=attachments,
            bind_to_roles=form.bind_to_roles,
        )
    except ChatNotFoundError as e:
        # Чужой или несуществующий чат не раскрывается: 404, как при отсутствии
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Чат не найден",
        ) from e
    except DoclingError as e:
        # Файл из чата не сконвертировался: отдельный контракт эндпоинта
        # (rag_error_handler отдаёт тело IngestResponseDTO — для чата не подходит)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Ошибка обработки файла: {e}",
        ) from e
    return ChatResponseDTO(response=response_text, chat_id=chat.chat_id)


@router.get("/limits", response_model=ChatUploadLimitsDTO, status_code=status.HTTP_200_OK)
async def get_upload_limits(
    settings: FromDishka[Settings],
    user: CurrentUser,
) -> ChatUploadLimitsDTO:
    """Возвращает лимиты загрузки вложений чата (ревью MR-2, п.4).

    Любому аутентифицированному пользователю (подписка не нужна): фронтенд
    показывает причину отказа до отправки и не теряет черновик сообщения.
    Общий лимит запроса согласован с client_max_body_size nginx фронтенда.
    """
    return ChatUploadLimitsDTO(
        max_files_per_message=settings.chat_max_files_per_message,
        max_file_size_bytes=settings.chat_max_file_size_bytes,
        max_request_size_bytes=settings.chat_max_request_size_bytes,
    )


@router.get("/files/{file_id}", status_code=status.HTTP_200_OK)
async def download_chat_file(
    file_id: str,
    service: FromDishka[ChatService],
    user: CurrentUser,
) -> Response:
    """Скачивает файл из истории чата (план, п.5): исходные байты по file_id.

    file_id — это doc_id документа, он же хранится в jsonb file-сообщений
    истории чата. Имя файла отдаётся в Content-Disposition по RFC 5987
    (filename*), чтобы браузер сохранил исходное (в т.ч. кириллическое) имя.

    Доступ — тем же ролям, что и к чату (vip_user/admin), плюс RBAC самого
    документа (ревью MR-2, п.1): файл, привязанный к ролям (флаг
    bind_to_roles при отправке), скачивает только пересечение ролей — тот
    же предикат, что фильтрует чанки в поиске (FileEntity.is_accessible).
    Без валидного токена — 401; нет подписки или чужие роли — 403; файл не
    найден — 404.
    """
    _check_chat_access(user.roles)
    file = await service.get_file(file_id)
    if file is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Файл не найден",
        )
    if not file.is_accessible(user.roles):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Нет доступа к файлу",
        )
    # filename="file" — ASCII-fallback (заголовки HTTP — latin-1, исходное
    # имя в т.ч. кириллическое сломало бы ответ); filename* (RFC 5987) —
    # то, по чему браузер реально сохранит файл
    quoted_name = quote(file.filename)
    return Response(
        content=file.content,
        media_type=file.content_type,
        headers={
            "Content-Disposition": f"attachment; filename=\"file\"; filename*=UTF-8''{quoted_name}"
        },
    )


@router.get("/chats", response_model=list[ChatSummaryDTO], status_code=status.HTTP_200_OK)
async def list_chats(
    service: FromDishka[ChatService],
    user_service: FromDishka[UserService],
    user: CurrentUser,
):
    """Возвращает список диалогов текущего пользователя, свежие первыми.

    Без валидной сессии — 401; без подписки (vip_user/admin) — 403.
    """
    _check_chat_access(user.roles)
    user_id = await _resolve_user_id(user_service, user.sub)
    chats = await service.list_chats(user_id)
    return [ChatSummaryDTO.model_validate(chat) for chat in chats]


@router.post("/chats", response_model=ChatSummaryDTO, status_code=status.HTTP_201_CREATED)
async def create_chat(
    request: ChatCreateDTO,
    service: FromDishka[ChatService],
    user_service: FromDishka[UserService],
    user: CurrentUser,
):
    """Создаёт пустой чат (клиент может создать диалог заранее).

    Без валидной сессии — 401; без подписки (vip_user/admin) — 403.
    """
    _check_chat_access(user.roles)
    user_id = await _resolve_user_id(user_service, user.sub)
    chat = await service.create_chat(user_id=user_id, title=request.title)
    return ChatSummaryDTO.model_validate(chat)


@router.get(
    "/chats/{chat_id}/messages",
    response_model=ChatMessagesResponseDTO,
    status_code=status.HTTP_200_OK,
)
async def get_chat_messages(
    chat_id: int,
    service: FromDishka[ChatService],
    user_service: FromDishka[UserService],
    user: CurrentUser,
):
    """Возвращает историю сообщений чата в хронологическом порядке.

    Чужой или несуществующий чат не раскрывается: ответ тот же, что и при
    отсутствии, — 404. Без подписки (vip_user/admin) — 403.
    """
    _check_chat_access(user.roles)
    user_id = await _resolve_user_id(user_service, user.sub)
    try:
        messages = await service.get_messages(user_id=user_id, chat_id=chat_id)
    except ChatNotFoundError as e:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Чат не найден",
        ) from e
    return ChatMessagesResponseDTO(
        chat_id=chat_id,
        messages=[
            MessageDTO(
                message_id=message.message_id,
                role=message.role,
                content=message.content,  # type: ignore[arg-type]
                created_at=message.created_at,
            )
            for message in messages
        ],
    )
