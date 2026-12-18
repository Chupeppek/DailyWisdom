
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

# Время, до которого модель временно недоступна.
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

            # Если обе модели временно недоступны,
            # ждём ближайшего восстановления.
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

                # Ошибки авторизации, неправильные запросы
                # и другие постоянные ошибки не маскируем.
                response.raise_for_status()

                data = response.json()

                try:
                    result = (
                        data["candidates"][0]
                        ["content"]["parts"][0]["text"]
                    )

                except (KeyError, IndexError, TypeError):
                    raise RuntimeError(
                        f"{model} вернула неожиданный ответ: {data}"
                    )

                if not result or not result.strip():
                    raise RuntimeError(
                        f"{model} вернула пустой ответ"
                    )

                if model == MODEL:
                    print(
                        f"DailyWisdom: ответ получен "
                        f"от основной модели {model}."
                    )
                else:
                    print(
                        f"DailyWisdom: резервная модель "
                        f"{model} успешно выполнила запрос."
                    )

                return result.strip()

            # Если все доступные модели отказали,
            # следующий проход проверит время восстановления.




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
    Gemini пишет короткую отдельную реплику-реакцию на совет,
    который только что сам сгенерировал для DailyWisdom.
    """

    if not advice or not advice.strip():
        raise ValueError("Нельзя создавать ответ на пустой совет")

    prompt = f"""
Ты — автор DailyWisdom. Перед тобой совет, который только что
появился в твоём собственном сборнике игровых и жизненных подсказок.

Напиши к нему отдельную короткую комичную реплику — словно автор
сам с улыбкой прокомментировал свою подсказку.

Правила:
- Только русский язык.
- Обычно 3–12 слов.
- Не повторяй и не пересказывай сам совет.
- Не объясняй шутку.
- Можно использовать лёгкую иронию или абсурд.
- Не упоминай названия игр и известных персонажей.
- Не советуй опасные действия, алкоголь, табак или наркотики.
- Верни только одну реплику без кавычек.

Совет:
{advice}
"""

    result = await generate_gemini(
        prompt,
        temperature=0.95
    )

    result = result.strip().strip('"«»“”')

    if not result:
        raise RuntimeError("Gemini вернул пустую реплику")

    return result



async def generate_daily_advice(
    category: str,
    recent_texts: list | None = None
) -> str:
    """
    Создаёт оригинальный совет DailyWisdom.
    Примеры задают стиль, но не должны копироваться.
    """

    category_instructions = {
        "everyday_absurd": """
Повседневный абсурд: узнаваемые бытовые ситуации,
неожиданные наблюдения и нелепые, но остроумные выводы.
Не обязательно давать прямую инструкцию.
""",
        "useful_ironic": """
Полезный совет с иронией: действительно применимая
и безопасная мысль о повседневной жизни, учёбе,
привычках, общении или организации дел.
Без нравоучений и лекций.
""",
        "chaos": """
Неожиданный хаос: странная идея, парадокс,
абсурдное правило или внезапный поворот мысли.
Юмор может быть совершенно нелогичным,
но должен быть понятным и безопасным.
""",
        "game_flavor": """
Редкие игровые элементы в обычной жизни:
инвентарь, задания, случайные события,
необычные существа и игровые механики.
Игровые образы должны быть редкой приправой,
а не обязательной темой каждого совета.
Не называй реальные игры и персонажей.
"""
    }

    if category not in category_instructions:
        raise ValueError(f"Неизвестная категория совета: {category}")

    # get_recent_advice_texts() возвращает записи от новых к старым.
    # Поэтому берём первые 40, а не последние 12.
    recent = [
        item.strip()
        for item in (recent_texts or [])[:40]
        if isinstance(item, str) and item.strip()
    ]

    examples = [
        "Не откладывай маленькое дело на потом: иногда оно "
        "успевает вырасти в полноценного босса с тремя полосками здоровья.",

        "Самый точный будильник — это мысль о том, что ты "
        "забыл выключить утюг. Даже если утюга у тебя нет.",

        "Храни важные заметки там, где сможешь их найти. "
        "Секретная папка под названием «новая папка 7» "
        "не считается надёжной системой.",

        "Иногда лучший способ принять решение — записать "
        "оба варианта на бумаге и обнаружить, что ты всё это "
        "время просто хотел бутерброд.",

        "Если день идёт не по плану, проверь сам план. "
        "Возможно, он вообще был составлен для другого человека.",

        "У каждого дома есть предмет, который никто не покупал, "
        "но выбросить его почему-то страшнее, чем оставить.",

        "Не спорь с микроволновкой о времени. Она всё равно "
        "знает, сколько длится одна минута на самом деле."
    ]

    prompt = f"""
Ты — автор DailyWisdom. Ты создаёшь коллекцию коротких,
оригинальных, остроумных и иногда абсурдных советов
для обычной жизни.

Твоя задача — придумать ОДИН совершенно новый совет.

КАТЕГОРИЯ:
{category_instructions[category]}

ПРИМЕРЫ ЖЕЛАЕМОГО СТИЛЯ:
Это примеры разнообразия, а не шаблоны для копирования.
Не используй те же ситуации, образы и шутки.

{json.dumps(examples, ensure_ascii=False, indent=2)}

ОБЯЗАТЕЛЬНЫЕ ПРАВИЛА РАЗНООБРАЗИЯ:

1. Не начинай каждый совет со слова «Если».
   Вообще не используй условную конструкцию в большинстве советов.

2. Чередуй способы подачи:
   - неожиданное наблюдение;
   - короткое правило;
   - парадокс;
   - ироничное предупреждение;
   - необычное сравнение;
   - практическая рекомендация;
   - абсурдное объяснение;
   - мини-сценарий;
   - неожиданный вывод;
   - псевдонаучное открытие.

3. Не используй постоянно конструкцию
   «сделай вид, будто...».

4. Не превращай каждую бытовую проблему
   в стратегическую операцию, научный эксперимент,
   секретную миссию или игровое событие.

5. Избегай повторения одних и тех же тем:
   носки, супермаркеты, кассы, тележки,
   чистка зубов, чайники и поиск ключей.
   Не используй их, если только не придумал
   действительно совершенно новую идею.

6. Не повторяй смысл, структуру, шутку или образ
   из последних советов.

7. Не пытайся искусственно вставить слово «совет»
   или начать текст с обращения к читателю.

8. Не каждый текст обязан содержать инструкцию.
   Иногда достаточно смешного наблюдения,
   неожиданного открытия или странного правила жизни.

9. Не делай текст мотивационной цитатой,
   нравоучением или длинным рассказом.

10. Пиши естественным русским языком.
    Обычно 1–2 предложения, максимум 350 символов.

11. Не используй опасные действия, оскорбления,
    алкоголь, табак или наркотики.

12. Не упоминай реальные названия игр,
    франшиз, брендов и известных персонажей.

ПОСЛЕДНИЕ СОВЕТЫ ИЗ КОЛЛЕКЦИИ:
Не повторяй их ситуации, образы, структуру и шутки.
Если новая идея хотя бы отдалённо напоминает одну из них,
придумай другую.

{json.dumps(recent, ensure_ascii=False, indent=2)}

ПЕРЕД ОТВЕТОМ ПРОВЕРЬ:
- Не начинается ли текст с типичного «Если ты...»?
- Не повторяет ли он знакомый бытовой сценарий?
- Не использует ли снова «сделай вид, будто...»?
- Есть ли в нём самостоятельная, неожиданная идея?

Если хотя бы один ответ указывает на повторение,
придумай другой совет.

Верни только текст одного нового совета.
"""

    result = await generate_gemini(
        prompt,
        temperature=1.1
    )

    result = result.strip().strip('"«»“”')

    if not result:
        raise RuntimeError("Gemini вернул пустой совет")

    if len(result) > 500:
        raise RuntimeError(
            f"Gemini вернул слишком длинный совет: {len(result)} символов"
        )

    return result


