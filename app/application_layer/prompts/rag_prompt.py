"""Шаблон системного промпта RAG: правила, история диалога, контекст чанков.

Сборка промпта ведётся в токенном бюджете (MR-2): окно контекста LLM
конечно, поэтому системные правила + история + чанки + текущее сообщение
сначала считаются токенайзером модели, а история заполняется в остаток
бюджета — от новых сообщений к старым.
"""

import asyncio

from app.across_layers.entities.chat_entity import MessageEntity
from app.across_layers.entities.scored_chunk import ScoredChunk
from app.application_layer.contracts.service_contracts.tokenizer_protocol import TokenizerProtocol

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

# Стратегия сжатия старой истории: обрезка каждого сообщения.
# TODO(план, п.1): заменить на суммаризацию более ранних сообщений моделью —
# пока выбрана обрезка, чтобы не блокировать пайплайн и не раздувать токены.
_COMPRESSED_MESSAGE_MAX_CHARS = 200

# Кеш длин сообщений в токенах: сообщения чата иммутабельны, длина не
# меняется — пересчитывать её на каждый ход диалога незачем. Ключ —
# (chat_id, message_id). Живёт в памяти процесса; рост ограничен числом
# сообщений всех чатов, при нехватке памяти кеш можно просто очищать.
_MESSAGE_TOKEN_CACHE: dict[tuple[int, int], int] = {}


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


def _compress(text: str) -> str:
    """Сжатое представление сообщения: обрезка до фиксированного объёма."""
    if len(text) > _COMPRESSED_MESSAGE_MAX_CHARS:
        return text[:_COMPRESSED_MESSAGE_MAX_CHARS].rstrip() + "…"
    return text


async def _message_token_counts(
    messages: list[MessageEntity], texts: list[str], tokenizer: TokenizerProtocol
) -> list[int]:
    """Считает длины сообщений в токенах, кешируя по (chat_id, message_id)."""

    async def one(message: MessageEntity, text: str) -> int:
        key = (message.chat_id, message.message_id)
        if key not in _MESSAGE_TOKEN_CACHE:
            _MESSAGE_TOKEN_CACHE[key] = len(await tokenizer.tokenize(text))
        return _MESSAGE_TOKEN_CACHE[key]

    return list(await asyncio.gather(*(one(m, t) for m, t in zip(messages, texts, strict=True))))


async def build_dialog_history(
    messages: list[MessageEntity],
    recent_limit: int,
    *,
    tokenizer: TokenizerProtocol,
    budget_tokens: int,
    max_old_messages: int = 30,
) -> str:
    """Собирает блок истории диалога в пределах токенного бюджета.

    Приоритеты заполнения (от новых сообщений к старым):
    1. Свежие recent_limit сообщений — целиком; не влезшее целиком берётся
       сжатым (превью); не влезшее и превью пропускается.
    2. Более ранние — сжатые, не более max_old_messages штук
       (потолок количества), пока не кончится бюджет (потолок токенов).

    Порядок строк в тексте — хронологический. При нулевом бюджете
    остаётся, как минимум, сжатое превью самого нового сообщения.
    """
    if not messages:
        return NO_HISTORY_PLACEHOLDER

    texts = [_message_text(m) for m in messages]
    counts = await _message_token_counts(messages, texts, tokenizer)

    recent = list(zip(messages[-recent_limit:], texts[-recent_limit:], counts[-recent_limit:], strict=True))
    # Из «старых» рассматриваем не более max_old_messages самых новых
    older = list(zip(messages[:-recent_limit], texts[:-recent_limit], counts[:-recent_limit], strict=True))[
        -max_old_messages:
    ]

    budget_left = budget_tokens
    selected: dict[int, str] = {}  # message_id -> текст для промпта

    # 1) Свежие — от новых к старым: целиком, иначе сжатое превью, иначе пропуск
    for message, text, count in reversed(recent):
        if count <= budget_left:
            selected[message.message_id] = text
            budget_left -= count
            continue
        preview = _compress(text)
        preview_tokens = len(await tokenizer.tokenize(preview))
        if preview_tokens <= budget_left:
            selected[message.message_id] = preview
            budget_left -= preview_tokens

    # 2) Старые — сжатые, от новых к старым, до исчерпания бюджета
    compressed: dict[int, str] = {}
    for message, text, _count in reversed(older):
        short = _compress(text)
        short_tokens = len(await tokenizer.tokenize(short))
        if short_tokens > budget_left:
            break  # более старые ценнее не станут — дальше не смотрим
        compressed[message.message_id] = short
        budget_left -= short_tokens

    # Диалог не должен исчезнуть полностью: оставляем превью самого нового
    if not selected and messages:
        selected[messages[-1].message_id] = _compress(texts[-1])

    lines: list[str] = []
    if compressed:
        lines.append(
            f"(сжатая история: {len(compressed)} более ранних сообщений, текст сокращён)"
        )
        for message, _text, _count in older:
            if message.message_id in compressed:
                lines.append(f"{_ROLE_LABELS[message.role]}: {compressed[message.message_id]}")
    for message, _text, _count in recent:
        if message.message_id in selected:
            lines.append(f"{_ROLE_LABELS[message.role]}: {selected[message.message_id]}")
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


async def assemble_system_prompt(
    chunks: list[ScoredChunk],
    *,
    messages: list[MessageEntity],
    current_message: str,
    recent_limit: int,
    max_old_messages: int,
    tokenizer: TokenizerProtocol,
    token_budget: int,
    answer_reserve: int,
) -> str:
    """Собирает системный промпт в пределах токенного бюджета (MR-2).

    Из бюджета token_budget вычитаются: резерв под ответ модели, служебный
    текст шаблона, блок контекста из чанков и текущее сообщение — остаток
    отдаётся истории диалога (см. build_dialog_history). Благодаря этому
    промпт целиком помещается в окно контекста LLM даже в длинных чатах.
    """
    context_text = build_context(chunks)
    template_tokens, context_tokens, current_tokens = await asyncio.gather(
        tokenizer.tokenize(SYSTEM_PROMPT_TEMPLATE),
        tokenizer.tokenize(context_text),
        tokenizer.tokenize(current_message),
    )
    history_budget = max(
        0,
        token_budget
        - answer_reserve
        - len(template_tokens)
        - len(context_tokens)
        - len(current_tokens),
    )
    history = await build_dialog_history(
        messages,
        recent_limit,
        tokenizer=tokenizer,
        budget_tokens=history_budget,
        max_old_messages=max_old_messages,
    )
    return SYSTEM_PROMPT_TEMPLATE.format(history=history, context=context_text)
