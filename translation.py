
import os
import json
import re
import httpx


MODEL = "gemini-3.5-flash-lite"
GEMINI_URL = (
    f"https://generativelanguage.googleapis.com/v1beta/"
    f"models/{MODEL}:generateContent"
)


def get_api_key():
    key = os.getenv("GEMINI_API_KEY")

    if not key:
        raise RuntimeError("Не задана переменная окружения GEMINI_API_KEY")

    return key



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

    async with httpx.AsyncClient(timeout=120) as client:
        response = await client.post(
            GEMINI_URL,
            headers=headers,
            json=payload
        )
        response.raise_for_status()
        data = response.json()

    try:
        result = data["candidates"][0]["content"]["parts"][0]["text"]
    except (KeyError, IndexError, TypeError):
        raise RuntimeError(
            f"Gemini вернул неожиданный ответ: {data}"
        )

    if not result or not result.strip():
        raise RuntimeError("Gemini вернул пустой ответ")

    return result.strip()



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

    Вход:
    [
        {"text": "...", "author": "..."},
        ...
    ]

    Выход:
    [
        {
            "original_text": "...",
            "text": "...",
            "original_author": "...",
            "author": "..."
        },
        ...
    ]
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
        # Дополнительная попытка извлечь JSON,
        # если модель всё-таки добавила лишний текст.
        match = re.search(r"\{.*\}", raw, re.DOTALL)

        if not match:
            raise RuntimeError("Gemini вернул некорректный JSON")

        result = json.loads(match.group(0))

    translations = result.get("translations")

    if not isinstance(translations, list):
        raise RuntimeError("В ответе Gemini отсутствует список translations")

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


async def generate_advice_reply(advice: str) -> str:
    """
    Создаёт короткий комичный ответ на совет.
    При ошибке возвращает обычное слово 'Совет'.
    """

    if not advice or not advice.strip():
        return "Совет"

    prompt = f"""
Ты — автор коротких, неожиданных и смешных реплик.

Тебе показывают случайный жизненный совет.
Придумай к нему короткий комичный ответ.

Правила:
- Ответ на русском языке.
- Желательно 3–12 слов.
- Юмор должен быть неожиданным, немного абсурдным.
- Не пересказывай сам совет.
- Не объясняй шутку.
- Не добавляй кавычки.
- Не используй оскорбления.
- Не поддерживай опасные действия.
- Верни только одну реплику.

Совет:
{advice}
"""

    try:
        result = await generate_gemini(
            prompt,
            temperature=0.9
        )

        return result.strip() or "Совет"

    except Exception:
        return "Совет"

