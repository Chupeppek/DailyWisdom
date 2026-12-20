
import os
import json
import re
import asyncio
import httpx


# =====================================================
# GEMINI: ОСНОВНАЯ И РЕЗЕРВНАЯ МОДЕЛИ
# =====================================================

MODEL = os.getenv(
    "GEMINI_MODEL",
    "gemini-3.5-flash-lite"
)

FALLBACK_MODEL = os.getenv(
    "GEMINI_FALLBACK_MODEL",
    "gemini-3.1-flash-lite"
)

GEMINI_API_URL = (
    "https://generativelanguage.googleapis.com/v1beta/"
    "models/{model}:generateContent"
)

MODEL_COOLDOWNS = {}


def get_api_key():
    key = os.getenv("GEMINI_API_KEY")

    if not key:
        raise RuntimeError(
            "Не задана переменная окружения GEMINI_API_KEY"
        )

    return key


def _duration_seconds(value):
    """Разбирает длительности Google API."""

    if not isinstance(value, str):
        return None

    match = re.fullmatch(
        r"\s*(\d+(?:\.\d+)?)\s*(ms|s|m|h)\s*",
        value
    )

    if not match:
        return None

    amount = float(match.group(1))
    unit = match.group(2)

    factor = {
        "ms": 0.001,
        "s": 1,
        "m": 60,
        "h": 3600
    }[unit]

    return amount * factor


def _get_retry_delay(response, attempt, is_rate_limit):

    delays = []

    retry_after = response.headers.get("Retry-After")

    if retry_after:
        try:
            delays.append(float(retry_after))
        except ValueError:
            parsed = _duration_seconds(retry_after)

            if parsed is not None:
                delays.append(parsed)

    try:
        body = response.json()
    except ValueError:
        body = {}

    error = body.get("error", {})

    for detail in error.get("details", []) if isinstance(error, dict) else []:

        if not isinstance(detail, dict):
            continue

        parsed = _duration_seconds(
            detail.get("retryDelay")
        )

        if parsed is not None:
            delays.append(parsed)

        metadata = detail.get("metadata", {})

        if isinstance(metadata, dict):

            parsed = _duration_seconds(
                metadata.get("quotaResetDelay")
            )

            if parsed is not None:
                delays.append(parsed)

    fallback = (
        min(30 * (2 ** min(attempt, 5)), 900)
        if is_rate_limit
        else min(2 ** attempt, 30)
    )

    return max([fallback, *delays])


# =====================================================
# GEMINI GENERATION
# =====================================================

async def generate_gemini(
    prompt: str,
    json_mode: bool = False,
    temperature: float = 0.2
):

    headers = {
        "x-goog-api-key": get_api_key(),
        "Content-Type": "application/json"
    }

    generation_config = {
        "temperature": temperature
    }

    if json_mode:
        generation_config["responseMimeType"] = "application/json"

    payload = {
        "contents": [
            {
                "parts": [
                    {"text": prompt}
                ]
            }
        ],
        "generationConfig": generation_config
    }

    models = list(dict.fromkeys([
        MODEL,
        FALLBACK_MODEL
    ]))

    async with httpx.AsyncClient(timeout=120) as client:

        while True:

            now = asyncio.get_running_loop().time()

            available_models = [
                model
                for model in models
                if MODEL_COOLDOWNS.get(model, 0) <= now
            ]

            if not available_models:

                next_available = min(
                    MODEL_COOLDOWNS[model]
                    for model in models
                )

                delay = max(
                    1,
                    next_available - now
                )

                print(
                    "DailyWisdom: обе модели Gemini "
                    "временно недоступны. "
                    f"Ожидание {delay:.0f} сек."
                )

                await asyncio.sleep(delay)
                continue

            for model in available_models:

                url = GEMINI_API_URL.format(
                    model=model
                )

                try:

                    response = await client.post(
                        url,
                        headers=headers,
                        json=payload
                    )

                except httpx.TransportError as error:

                    MODEL_COOLDOWNS[model] = (
                        asyncio.get_running_loop().time() + 60
                    )

                    print(
                        f"DailyWisdom: ошибка соединения "
                        f"с {model}: {error}. "
                        "Переключаемся на другую модель."
                    )

                    continue

                if response.status_code == 429:

                    delay = _get_retry_delay(
                        response,
                        0,
                        True
                    )

                    MODEL_COOLDOWNS[model] = (
                        asyncio.get_running_loop().time() + delay
                    )

                    print(
                        f"DailyWisdom: {model} получила 429. "
                        f"Отключаем её на {delay:.0f} сек."
                    )

                    continue

                if response.status_code in (
                    500, 502, 503, 504
                ):

                    print(
                        f"DailyWisdom: {model} вернула "
                        f"{response.status_code}. "
                        "Пробуем резервную модель."
                    )

                    MODEL_COOLDOWNS[model] = (
                        asyncio.get_running_loop().time() + 60
                    )

                    continue

                response.raise_for_status()

                data = response.json()

                try:
                    candidate = data["candidates"][0]

                except (KeyError, IndexError, TypeError):
                    raise RuntimeError(
                        f"{model} не вернула кандидата: {data}"
                    )

                finish_reason = candidate.get("finishReason")

                parts = (
                    candidate.get("content", {})
                    .get("parts", [])
                )

                result = "".join(
                    part.get("text", "")
                    for part in parts
                    if isinstance(part, dict)
                    and isinstance(part.get("text"), str)
                )

                if finish_reason != "STOP":

                    print(
                        f"DailyWisdom: {model}: "
                        f"finishReason={finish_reason}, "
                        f"parts={len(parts)}, "
                        f"text_length={len(result)}"
                    )

                    raise RuntimeError(
                        f"{model}: генерация завершилась "
                        f"некорректно: {finish_reason}"
                    )

                if not result.strip():
                    raise RuntimeError(
                        f"{model} вернула пустой текст"
                    )

                if len(result.strip()) < 10:
                    print(
                        f"DailyWisdom WARNING: очень короткий "
                        f"ответ от {model}: {result!r}"
                    )

                return result.strip()

            # Если все доступные модели отказали,
            # следующий проход проверит время восстановления.


# =====================================================
# ПЕРЕВОДЫ ЦИТАТ
# =====================================================

async def translate_to_russian(text: str):

    if not text or not text.strip():
        raise ValueError("Нельзя переводить пустой текст")

    prompt = f"""
Переведи следующую цитату на естественный литературный русский язык.

Сохрани:
- исходный смысл;
- стиль автора;
- краткость и структуру;
- эмоциональную окраску.

Не добавляй пояснений, комментариев или кавычек.
Верни только перевод.

Цитата:
{text}
"""

    return await generate_gemini(prompt)


async def translate_author_to_russian(author: str):

    if not author or not author.strip():
        return "Неизвестный автор"

    prompt = f"""
Передай имя или обозначение автора русскими буквами.

Правила:
- Имена и фамилии людей транслитерируй.
- Названия коллективных авторов и обозначения вроде
  "Chinese Proverb" переводи на русский по смыслу.
- Не добавляй пояснений и комментариев.
- Верни только результат.

Автор:
{author}
"""

    return await generate_gemini(prompt)


async def translate_quotes_batch(quotes: list):
    """
    Переводит пакет цитат и авторов одним запросом Gemini.
    """

    if not quotes:
        return []

    if len(quotes) > 20:
        raise ValueError("Один пакет не должен превышать 20 цитат")

    source = []

    for index, quote in enumerate(quotes):

        text = quote.get("text", "")
        author = quote.get("author", "Неизвестный автор")

        if not text or not text.strip():
            raise ValueError(
                f"У цитаты с индексом {index} пустой текст"
            )

        source.append({
            "index": index,
            "text": text,
            "author": author
        })

    prompt = f"""
Переведи цитаты на русский язык.

Для каждой цитаты:
1. Переведи текст на естественный литературный русский.
2. Сохрани смысл, стиль и эмоциональную окраску.
3. Передай имя автора русскими буквами.
4. Если автор — коллективное обозначение или пословица,
   переведи обозначение по смыслу.
5. Не придумывай авторов и не меняй их.

Верни только JSON следующего формата:

{{
  "translations": [
    {{
      "index": 0,
      "text_ru": "Переведённая цитата",
      "author_ru": "Имя автора"
    }}
  ]
}}

Количество элементов должно точно совпадать
с количеством входных цитат.
Не пропускай элементы и не меняй их индексы.

Входные цитаты:
{json.dumps(source, ensure_ascii=False)}
"""

    raw = await generate_gemini(prompt, json_mode=True)

    try:
        result = json.loads(raw)

    except json.JSONDecodeError:

        match = re.search(r"\{.*\}", raw, re.DOTALL)

        if not match:
            raise RuntimeError("Gemini вернул некорректный JSON")

        result = json.loads(match.group(0))

    translations = result.get("translations")

    if not isinstance(translations, list):
        raise RuntimeError(
            "В ответе Gemini отсутствует список translations"
        )

    if len(translations) != len(source):
        raise RuntimeError(
            f"Ожидалось {len(source)} переводов, "
            f"получено {len(translations)}"
        )

    by_index = {}

    for item in translations:

        index = item.get("index")

        if not isinstance(index, int) or index not in range(len(source)):
            raise RuntimeError("Gemini вернул неправильный индекс")

        if index in by_index:
            raise RuntimeError("Gemini повторил индекс цитаты")

        translated_text = item.get("text_ru")
        translated_author = item.get("author_ru")

        if not isinstance(translated_text, str) or not translated_text.strip():
            raise RuntimeError(f"Пустой перевод цитаты {index}")

        if not isinstance(translated_author, str) or not translated_author.strip():
            raise RuntimeError(f"Пустой перевод автора {index}")

        by_index[index] = {
            "original_text": source[index]["text"],
            "text": translated_text.strip(),
            "original_author": source[index]["author"],
            "author": translated_author.strip()
        }

    if len(by_index) != len(source):
        raise RuntimeError("Не все цитаты получили переводы")

    return [by_index[i] for i in range(len(source))]


# =====================================================
# ТЕХНИЧЕСКАЯ ПРОВЕРКА ТЕКСТА
# =====================================================

MAX_ADVICE_LENGTH = 120
MAX_REPLY_LENGTH = 120


def validate_advice_style(text: str, recent_texts=None):
    if not isinstance(text, str) or not text.strip():
        return False, "Пустой совет"

    if len(text.strip()) > MAX_ADVICE_LENGTH:
        return False, f"Слишком длинный совет: {len(text.strip())} символов"

    return True, "OK"


# =====================================================
# ОТВЕТ GEMINI НА СОВЕТ
# =====================================================

async def generate_advice_reply(advice: str) -> str:

    if not advice or not advice.strip():
        raise ValueError("Нельзя создавать ответ на пустой совет")

    prompt = f"""
Ниже приведены примеры пар «совет — ответ»:

СОВЕТ:
В лесу живут прекрасные дриады и эльфийки.
ОТВЕТ:
Но спиной к ним не стой.

СОВЕТ:
Будь аккуратнее с шутами.
ОТВЕТ:
Гаер подрожает соловью, но скрывает ворона под маской.

СОВЕТ:
Исследуй далекие земли.
ОТВЕТ:
И всегда имей при себе горсть монет.

СОВЕТ:
Всегда держи запас гномьего хлеба.
ОТВЕТ:
На вкус он так себе, но выручает.

СОВЕТ:
Поройся в старом плаще.
ОТВЕТ:
Авось найдется кусок бычьего сала.

СОВЕТ:
Ходи на ярмарки.
ОТВЕТ:
Бочка хорошего меда всегда пригодится.

СОВЕТ:
Если вселенная бесконечна.
ОТВЕТ:
Это и пугает.

СОВЕТ:
Залети к дварфам на эль.
ОТВЕТ:
Они отличные ребята.

СОВЕТ:
Сначала хмель.
ОТВЕТ:
Дракон потом.

СОВЕТ:
Смысл жизни бесполезно искать.
ОТВЕТ:
Ведь ее смысл это никогда его не найти.

СОВЕТ:
Каждая планета находит своего спутника.
ОТВЕТ:
А пока ною на луну.

СОВЕТ:
Второй жизни нет не в замках не в тавернах.
ОТВЕТ:
А мне вторая не нужна, мне б разобраться с первой.

СОВЕТ:
Эльфийки обожают звук лютни.
ОТВЕТ:
Одна серенада, и она твоя, почти.

СОВЕТ:
Гномы отлично владеют мандолиной.
ОТВЕТ:
Не смотря на их рост.

СОВЕТ:
Звезды.
ОТВЕТ:
Да.

СОВЕТ:
Ой-ой-ой-ой-ой, ой-ой-ой-ой-ой
ОТВЕТ:
Задом к трону намертво прилип наш король.

СОВЕТ:
Ведьмы прекрасны.
ОТВЕТ:
Не спеши брать факел.

Создай ответ к новому совету, ориентируясь на приведённые примеры.
Сам совет уже дан ниже. Напиши только ответ к нему.

СОВЕТ:
{advice}
ОТВЕТ:
"""

    for attempt in range(3):
        try:
            result = await generate_gemini(prompt, temperature=1.0)
        except RuntimeError as error:
            print(
                "DailyWisdom: ошибка генерации ответа: "
                f"{error}. Попытка {attempt + 1}/3."
            )
            continue

        result = result.strip().strip('"«»“”')
        if result and len(result) <= MAX_REPLY_LENGTH:
            return result

        print(
            "DailyWisdom: ответ пустой или слишком длинный. "
            f"Попытка {attempt + 1}/3."
        )

    raise RuntimeError("Не удалось получить корректный ответ Gemini")


# =====================================================
# ГЕНЕРАЦИЯ СОВЕТОВ DAILYWISDOM
# =====================================================

async def generate_daily_advice(
    category: str = None,
    recent_texts: list | None = None
) -> str:
    """
    Генерирует один новый совет по примерам.
    Аргументы category и recent_texts оставлены для совместимости
    с существующим кодом сервера и больше не влияют на генерацию.
    """

    prompt = f"""
Ниже приведены примеры из коллекции DailyWisdom.
Каждый пример состоит из совета и ответа на него.

СОВЕТ:
В лесу живут прекрасные дриады и эльфийки.
ОТВЕТ:
Но спиной к ним не стой.

СОВЕТ:
Будь аккуратнее с шутами.
ОТВЕТ:
Гаер подрожает соловью, но скрывает ворона под маской.

СОВЕТ:
Исследуй далекие земли.
ОТВЕТ:
И всегда имей при себе горсть монет.

СОВЕТ:
Всегда держи запас гномьего хлеба.
ОТВЕТ:
На вкус он так себе, но выручает.

СОВЕТ:
Поройся в старом плаще.
ОТВЕТ:
Авось найдется кусок бычьего сала.

СОВЕТ:
Ходи на ярмарки.
ОТВЕТ:
Бочка хорошего меда всегда пригодится.

СОВЕТ:
Если вселенная бесконечна.
ОТВЕТ:
Это и пугает.

СОВЕТ:
Залети к дварфам на эль.
ОТВЕТ:
Они отличные ребята.

СОВЕТ:
Сначала хмель.
ОТВЕТ:
Дракон потом.

СОВЕТ:
Смысл жизни бесполезно искать.
ОТВЕТ:
Ведь ее смысл это никогда его не найти.

СОВЕТ:
Каждая планета находит своего спутника.
ОТВЕТ:
А пока ною на луну.

СОВЕТ:
Второй жизни нет не в замках не в тавернах.
ОТВЕТ:
А мне вторая не нужна, мне б разобраться с первой.

СОВЕТ:
Эльфийки обожают звук лютни.
ОТВЕТ:
Одна серенада, и она твоя, почти.

СОВЕТ:
Гномы отлично владеют мандолиной.
ОТВЕТ:
Не смотря на их рост.

СОВЕТ:
Звезды.
ОТВЕТ:
Да.

СОВЕТ:
Ой-ой-ой-ой-ой, ой-ой-ой-ой-ой
ОТВЕТ:
Задом к трону намертво прилип наш король.

СОВЕТ:
Ведьмы прекрасны.
ОТВЕТ:
Не спеши брать факел.

Создай ОДИН новый совет для DailyWisdom, ориентируясь на эти примеры.
Верни только совет. Не добавляй ответ, пояснения, нумерацию или кавычки.
"""

    for attempt in range(5):
        try:
            result = await generate_gemini(
                prompt,
                temperature=1.15
            )
        except RuntimeError as error:
            print(
                "DailyWisdom: ошибка генерации совета: "
                f"{error}. Попытка {attempt + 1}/5."
            )
            continue

        result = result.strip().strip('"«»“”')
        valid, reason = validate_advice_style(result)

        if valid:
            return result

        print(
            "DailyWisdom: совет отклонён: "
            f"{reason}. Попытка {attempt + 1}/5."
        )

    raise RuntimeError("Gemini не смогла создать корректный совет")
