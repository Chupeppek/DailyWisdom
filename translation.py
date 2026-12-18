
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
# ЗАЩИТА ОТ ПОВТОРЯЮЩИХСЯ ШАБЛОНОВ
# =====================================================

MAX_ADVICE_LENGTH = 120
MAX_REPLY_LENGTH = 120

FORBIDDEN_OPENINGS = [
    r"^один старый мудрец",
    r"^однажды один мудрец",
    r"^как говорил (?:один )?(?:старый )?мудрец",
    r"^древний мудрец",
    r"^старый мудрец",
    r"^мудрецы говорили",
    r"^древние говорили",
    r"^запомни",
    r"^никогда не забывай",
    r"^в старые времена",
    r"^есть одна старая поговорка",
]


def normalize_opening(text: str) -> str:

    text = text.lower().strip()
    text = re.sub(r"[^\w\s]", "", text)

    return " ".join(text.split())


def is_complete_text(text: str, min_length: int = 10) -> bool:

    if not isinstance(text, str):
        return False

    text = text.strip()

    if len(text) < min_length:
        return False

    return bool(
        re.search(r'[.!?…][»"”\']?$', text)
    )


def validate_advice_style(text: str, recent_texts=None):

    if not text or not text.strip():
        return False, "Пустой совет"

    if not is_complete_text(text, min_length=15):
        return False, "Незавершённое предложение"

    if len(text) > MAX_ADVICE_LENGTH:
        return False, (
            f"Слишком длинный совет: {len(text)} символов"
        )

    normalized = normalize_opening(text)

    for pattern in FORBIDDEN_OPENINGS:

        if re.search(pattern, normalized):
            return False, "Шаблонное вступление"

    new_words = normalized.split()[:7]

    for old_text in (recent_texts or []):

        old_words = normalize_opening(old_text).split()[:7]

        if len(new_words) < 3 or len(old_words) < 3:
            continue

        common = 0

        for a, b in zip(new_words, old_words):

            if a != b:
                break

            common += 1

        if common >= 4:
            return False, "Повторяющееся начало совета"

    return True, "OK"


# =====================================================
# ОТВЕТ GEMINI НА СОВЕТ
# =====================================================

async def generate_advice_reply(advice: str) -> str:

    if not advice or not advice.strip():
        raise ValueError(
            "Нельзя создавать ответ на пустой совет"
        )

    prompt = f"""
Ты — второй голос DailyWisdom.

Напиши короткую ироничную реплику к совету.
Она должна дополнять его, а не пересказывать.

Стиль:
- Сухой юмор, лёгкий абсурд.
- Иногда приключенческая атмосфера.
- Без обязательной магии и фэнтези.

Правила:
- Только русский язык.
- Максимум 120 символов.
- Предпочтительно одно короткое предложение.
- Не повторяй совет.
- Не используй названия игр и персонажей.
- Верни только реплику без кавычек.

Совет:
{advice}
"""

    for attempt in range(3):

        try:

            result = await generate_gemini(
                prompt,
                temperature=1.0
            )

        except RuntimeError as error:

            print(
                "DailyWisdom: ошибка генерации ответа: "
                f"{error}. Попытка {attempt + 1}/3."
            )

            continue

        result = result.strip().strip('"«»“”')

        if (
            result
            and len(result) <= MAX_REPLY_LENGTH
            and is_complete_text(result, min_length=5)
        ):
            return result

        print(
            "DailyWisdom: ответ слишком длинный, "
            "короткий или незавершённый. "
            f"Попытка {attempt + 1}/3."
        )

        prompt += (
            "\nПредыдущий вариант не подошёл. "
            "Напиши совершенно новую короткую реплику. "
            "Максимум 120 символов. "
            "Обязательно закончи предложение."
        )

    raise RuntimeError(
        "Не удалось получить корректный ответ Gemini"
    )


# =====================================================
# ГЕНЕРАЦИЯ СОВЕТОВ DAILYWISDOM
# =====================================================

async def generate_daily_advice(
    category: str,
    recent_texts: list | None = None
) -> str:

    category_instructions = {

        "everyday_absurd": """
Бытовой рандом с атмосферой приключенческого мира.
Обычные вещи и ситуации могут описываться так, будто
это часть жизни большого королевства, деревни или похода.
Но сама ситуация должна оставаться узнаваемой и земной.
""",

        "useful_ironic": """
Короткая действительно полезная мысль о жизни, учёбе,
привычках, общении или повседневных делах.
Подавай её с иронией и лёгким духом старой мудрости,
без нравоучений и мотивационных лозунгов.
""",

        "chaos": """
Неожиданный абсурд, странное наблюдение, парадокс
или внезапный поворот мысли.
""",

        "game_flavor": """
Приключенческое фэнтези с ощущением большого живого мира:
древние королевства, походы, таверны, руины, леса,
горы, гоблины, гномы, дварфы, странные существа,
торговцы, ремесленники, короли и случайные события.
Используй такие образы естественно и дозированно.
Не превращай каждый совет в описание квеста или битвы.
Не делай магию обязательной частью текста.
"""
    }

    if category not in category_instructions:
        raise ValueError(
            f"Неизвестная категория совета: {category}"
        )

    recent = [
        item.strip()
        for item in (recent_texts or [])[:40]
        if isinstance(item, str) and item.strip()
    ]

    examples = [
        "Внешность обманчива.",
        "Гоблины повсюду.",
        "Исследуй далёкие земли.",
        "Не сиди на холодном.",
        "Всегда имей запас гномьего хлеба.",
        "В лесу живут прекрасные дриады и эльфийки.",
        "Голос подражает соловью, но скрывает ворона под маской.",
        "У дварфов самый вкусный эль на всея земле.",
        "Всегда буррито!",
        "Всегда бери два яблока.",
        "Не пей отбеливатель.",
        "Разрывать атомы — не лучшая идея.",
        "А говорят, король-то ножками до пола не достаёт. Ха!",
        "Рано или поздно каждая планета находит себе спутника.",
        "А говорят, Вселенная бесконечна.",
        "Маги — чрезвычайно интересные собеседники.",
        "Лишняя батарейка всегда пригодится."
    ]

    prompt = f"""
Ты — автор DailyWisdom. Ты создаёшь коллекцию коротких
советов, наблюдений и странных мудростей для вымышленного,
но очень живого мира.

## ГЛАВНЫЙ ВАЙБ

Представь смесь из трёх настроений:

1. Эпическое приключенческое фэнтези: древние королевства,
   леса, горы, руины, таверны, гоблины, гномы, дварфы,
   странники, короли, торговцы и внезапные события.
   Мир должен ощущаться большим, древним и немного нелепым.

2. Мир-песочница, в котором постоянно что-то происходит:
   маленькие случайности могут менять судьбы поселений,
   странные существа живут своей жизнью, а у каждого
   события будто есть собственная история.

3. Ироничная, немного хулиганская и местами абсурдная
   авторская подача: смешные наблюдения, неожиданные
   сравнения, простая житейская мудрость и редкая философия.

Это вдохновение атмосферой, а не просьба копировать
конкретные игры, песни, тексты, персонажей или узнаваемые фразы.
Не используй названия Warcraft, WorldBox, Dracondaz
и не цитируй существующие произведения.

## БАЛАНС ТЕМ

Не делай сборник сплошным фэнтези.

- Часть советов может быть прямо из приключенческого мира:
  о странниках, существах, королевствах, походах и древних местах.
- Часть — о совершенно обычной жизни, но с таким же
  необычным, слегка сказочным взглядом.
- Иногда добавляй короткую философскую мысль о времени,
  судьбе, дружбе, одиночестве, случайности или устройстве мира.
- Иногда допускай чистый бытовой рандом, который неожиданно
  хорошо вписывается в общий характер сборника.

Даже бытовая мысль может иметь дух старой легенды,
но не нужно каждый раз упоминать магию, монстров или королей.
Фэнтези — это атмосфера, а не обязательный набор существительных.

## КАТЕГОРИЯ ЭТОГО СОВЕТА

{category_instructions[category]}

## ПРИМЕРЫ ЖЕЛАЕМОГО ВАЙБА

Эти короткие примеры показывают диапазон интонаций:
от фэнтезийной странности до бытовой мысли и философии.
Не копируй их дословно, не переставляй слова и не создавай
советы на ту же самую шутку.

{json.dumps(examples, ensure_ascii=False, indent=2)}

## КАК ПИСАТЬ

1. Совет должен быть коротким: 1–3 предложения.
   Предпочтительно 1 предложение. Обычно 5–25 слов.
   Максимум 120 символов.
2. Он должен звучать естественно, живо и запоминаться.
3. Не каждый совет обязан быть прямой инструкцией.
   Это может быть наблюдение, правило, предупреждение,
   парадокс, философская мысль или странный факт.
4. Чередуй формы:
   - короткое повелительное правило;
   - мудрое наблюдение;
   - абсурдное предупреждение;
   - фэнтезийная мини-мудрость;
   - бытовая ситуация с неожиданным выводом;
   - философская мысль;
   - странное, но звучное утверждение.
5. Не начинай большинство советов со слова «Если».
6. Не используй постоянно конструкции «сделай вид»,
   «запомни», «никогда не забывай» и «всегда помни».
7. Не превращай каждый совет в квест, битву, пророчество,
   магический ритуал или игровую инструкцию.
8. Не перегружай текст прилагательными и перечислениями.
9. Не пиши длинные истории, диалоги, стихи,
   мотивационные цитаты или нравоучения.
10. Не добавляй пояснений к самому совету.
11. Не используй чрезмерно современный мемный сленг.
    Язык может быть разговорным, но должен подходить
    и фэнтезийному миру, и обычной жизни.
12. Не романтизируй опасные действия. Не советуй употреблять
    алкоголь, табак, наркотики, яды или опасные вещества.

## РАЗНООБРАЗИЕ

Не зацикливайся на одних и тех же образах.
Чередуй бытовые темы, природу, путешествия, ремёсла,
погоду, странные существа, отношения между людьми,
время, случайность, еду, вещи, города и устройство мира.

Не повторяй постоянно гоблинов, гномов, эльфов,
дварфов, королей, магов, таверны или драконов.
Фэнтезийные элементы должны появляться естественно,
а иногда их не должно быть совсем.

Не повторяй смысл, ситуацию, образ, шутку или структуру
из последних советов. Если идея похожа на один из них,
придумай другую.

## ПОСЛЕДНИЕ СОВЕТЫ ИЗ КОЛЛЕКЦИИ

Это самые свежие записи. Используй их только для проверки
разнообразия. Не продолжай их темы и не перефразируй их.

{json.dumps(recent, ensure_ascii=False, indent=2)}

## ПРОВЕРКА ПЕРЕД ОТВЕТОМ

Перед отправкой проверь:
- Совет укладывается в 1–3 коротких предложения?
- В нём есть характер DailyWisdom, а не безликая фраза?
- Не слишком ли он похож на обычную мотивационную цитату?
- Не перегружен ли он фэнтези, магией или игровыми словами?
- Не повторяет ли он недавнюю тему или шутку?
- Длина не превышает 120 символов?
- Предложение полностью закончено?

Если совет длинный, банальный или похожий на предыдущие,
придумай новый.

Верни только один готовый совет. Без кавычек,
нумерации, пояснений и дополнительных комментариев.
"""

    for attempt in range(5):

        current_prompt = prompt

        if attempt > 0:

            current_prompt += """

ПРЕДЫДУЩИЙ ВАРИАНТ НЕ ПОДОШЁЛ.

Придумай совершенно другую идею.
Не используй мудрецов, древние поговорки,
шаблонные вступления и знакомую структуру.
Начни текст совершенно иначе.

Максимум 120 символов.
Обязательно закончи предложение.
"""

        try:

            result = await generate_gemini(
                current_prompt,
                temperature=1.15
            )

        except RuntimeError as error:

            print(
                "DailyWisdom: ошибка генерации совета: "
                f"{error}. Попытка {attempt + 1}/5."
            )

            continue

        result = result.strip().strip('"«»“”')

        valid, reason = validate_advice_style(
            result,
            recent
        )

        if valid:
            return result

        print(
            "DailyWisdom: совет отклонён: "
            f"{reason}. Попытка {attempt + 1}/5."
        )

    raise RuntimeError(
        "Gemini не смог создать завершённый "
        "совет без повторяющегося шаблона"
    )
