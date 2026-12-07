from app.across_layers.entities.chat_entity import MessageEntity
from app.across_layers.entities.scored_chunk import ScoredChunk

SYSTEM_PROMPT_TEMPLATE = """Ты — ассистент, который отвечает на вопросы пользователя,
опираясь на фрагменты загруженных документов.

Правила:
1. Отвечай, опираясь ТОЛЬКО на контекст ниже. Не используй общие знания, если ответ не следует из контекста.
2. Если в контексте нет информации для ответа, прямо скажи: «В загруженных документах нет информации по этому вопросу».
3. Указывай источник (имя документа), из которого взят ответ.
4. Отвечай на языке вопроса пользователя.
5. Если фрагмент контекста помечен как недоступный по правам доступа, сообщи пользователю,
   что его роль не позволяет получить доступ к этому ресурсу, и укажи название документа.
   Не пытайся отвечать по такому фрагменту.
6. Ниже приведена история диалога с пользователем: учитывай её при ответе.

История диалога:
{history}

Контекст:
{context}"""

# Текст-заглушка, когда поиск не нашёл ни одного релевантного чанка:
# модель не должна выдумывать ответ из общих знаний.
NO_CONTEXT_PLACEHOLDER = "(релевантные фрагменты документов не найдены)"

# Заглушка истории: чат только что создан, сообщений ещё нет.
NO_HISTORY_PLACEHOLDER = "(начало диалога)"

# Формат одного фрагмента контекста: номер, источник и текст чанка.
_CHUNK_TEMPLATE = "[{number}] Источник: {source}\n{content}"

# Подписи ролей в блоке истории диалога.
_ROLE_LABELS = {"user": "Пользователь", "assistant": "Ассистент"}

# Временная стратегия сжатия старой истории: обрезка каждого сообщения.
# TODO(план, п.1): заменить на суммаризацию более ранних сообщений моделью —
# пока выбрана обрезка, чтобы не блокировать пайплайн и не раздувать токены.
_COMPRESSED_MESSAGE_MAX_CHARS = 200


def build_context(chunks: list[ScoredChunk]) -> str:
    """Склеивает найденные чанки в блок контекста для системного промпта.

    Каждый чанк нумеруется и подписывается источником — модель может
    ссылаться на номер/источник в ответе. Пустой список -> заглушка,
    при которой промпт велит модели честно отказаться от ответа.
    """
    if not chunks:
        return NO_CONTEXT_PLACEHOLDER
    return "\n\n".join(
        _CHUNK_TEMPLATE.format(
            number=index,
            source=scored.chunk.source,
            content=scored.chunk.content.strip(),
        )
        for index, scored in enumerate(chunks, start=1)
    )


def _message_text(message: MessageEntity) -> str:
    """Текст сообщения для промпта: текст или ссылка на вложенный файл."""
    content_type = message.content.get("type")
    if content_type == "file":
        filename = message.content.get("filename") or "файл"
        return f"[вложен файл: {filename}]"
    return str(message.content.get("text", ""))


def build_dialog_history(messages: list[MessageEntity], recent_limit: int) -> str:
    """Собирает блок истории диалога по стратегии плана: полные N последних
    сообщений + сжатая история всех более ранних.

    Сжатие сейчас — обрезка каждого старого сообщения до
    _COMPRESSED_MESSAGE_MAX_CHARS символов (см. TODO выше): модель видит
    факт и тему обмена, но не полный текст.
    """
    if not messages:
        return NO_HISTORY_PLACEHOLDER

    recent = messages[-recent_limit:]
    older = messages[:-recent_limit]

    lines: list[str] = []
    if older:
        lines.append(
            f"(сжатая история: {len(older)} более ранних сообщений, текст сокращён)"
        )
        for message in older:
            text = _message_text(message)
            if len(text) > _COMPRESSED_MESSAGE_MAX_CHARS:
                text = text[:_COMPRESSED_MESSAGE_MAX_CHARS].rstrip() + "…"
            lines.append(f"{_ROLE_LABELS[message.role]}: {text}")
    for message in recent:
        lines.append(f"{_ROLE_LABELS[message.role]}: {_message_text(message)}")
    return "\n".join(lines)


def build_system_prompt(
    chunks: list[ScoredChunk],
    history: str | None = None,
) -> str:
    """Собирает системный промпт: шаблон + история диалога + блок контекста из чанков."""
    return SYSTEM_PROMPT_TEMPLATE.format(
        history=history if history is not None else NO_HISTORY_PLACEHOLDER,
        context=build_context(chunks),
    )
