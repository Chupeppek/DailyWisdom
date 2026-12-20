
import os
import json
import re
import asyncio
import random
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
# ПРОВЕРКА ФОРМАТА И РАЗНООБРАЗИЯ
# =====================================================

MAX_ADVICE_LENGTH = 120
MAX_REPLY_LENGTH = 120

WARNING_STARTERS = {
    "остерегайся",
    "опасайся",
    "берегись",
    "оберегай",
    "береги",
    "избегай"
}

ROLE_LABEL_RE = re.compile(
    r"(?i)(?:^|[\n\r])\s*(?:СОВЕТ|ОТВЕТ)\s*:"
)


def _clean_generated_text(
    text: str,
    expected_label: str | None = None
) -> str:

    if not isinstance(text, str):
        return ""

    text = text.strip().strip('"«»“”')

    if expected_label:
        text = re.sub(
            rf"(?i)^\s*{re.escape(expected_label)}\s*:\s*",
            "",
            text,
            count=1
        ).strip()

    return text.strip().strip('"«»“”')


def _normalize_for_comparison(text: str) -> str:

    text = text.lower().strip()
    text = re.sub(r"[^\w\s]", " ", text)

    return " ".join(text.split())


def validate_advice_style(text: str, recent_texts=None):

    if not isinstance(text, str) or not text.strip():
        return False, "Пустой совет"

    text = text.strip()

    if (
        ROLE_LABEL_RE.search(text)
        or re.search(r"(?i)\b(?:СОВЕТ|ОТВЕТ)\s*:", text)
    ):
        return False, "В тексте осталась служебная метка"

    if len(text) > MAX_ADVICE_LENGTH:
        return False, f"Слишком длинный совет: {len(text)} символов"

    normalized = _normalize_for_comparison(text)
    words = normalized.split()

    if not words:
        return False, "Пустой совет после очистки"

    recent_starts = []

    for old_text in (recent_texts or []):

        if isinstance(old_text, str) and old_text.strip():

            old_words = _normalize_for_comparison(old_text).split()

            if old_words:
                recent_starts.append(old_words)

    first_word = words[0]

    if first_word in WARNING_STARTERS and any(
        old[0] == first_word for old in recent_starts
    ):
        return False, f"Повторяется начало «{first_word}»"

    if len(words) >= 2:

        for old in recent_starts:

            if len(old) >= 2 and words[:2] == old[:2]:
                return False, "Повторяется конструкция начала"

    return True, "OK"


# =====================================================
# ПРИМЕРЫ
# =====================================================

EXAMPLE_PAIRS = [
    ("В лесу живут прекрасные дриады и эльфийки.",
     "Но спиной к ним не стой."),

    ("Будь аккуратнее с шутами.",
     "Гаер подрожает соловью, но скрывает ворона под маской."),

    ("Исследуй далекие земли.",
     "И всегда имей при себе горсть монет."),

    ("Всегда держи запас гномьего хлеба.",
     "На вкус он так себе, но выручает."),

    ("Поройся в старом плаще.",
     "Авось найдется кусок бычьего сала."),

    ("Ходи на ярмарки.",
     "Бочка хорошего меда всегда пригодится."),

    ("Если вселенная бесконечна.",
     "Это и пугает."),

    ("Залети к дварфам на эль.",
     "Они отличные ребята."),

    ("Сначала хмель.",
     "Дракон потом."),

    ("Смысл жизни бесполезно искать.",
     "Ведь ее смысл это никогда его не найти."),

    ("Каждая планета находит своего спутника.",
     "А пока ною на луну."),

    ("Второй жизни нет не в замках не в тавернах.",
     "А мне вторая не нужна, мне б разобраться с первой."),

    ("Эльфийки обожают звук лютни.",
     "Одна серенада, и она твоя, почти."),

    ("Гномы отлично владеют мандолиной.",
     "Не смотря на их рост."),

    ("Звезды.",
     "Да."),

    ("Ой-ой-ой-ой-ой, ой-ой-ой-ой-ой",
     "Задом к трону намертво прилип наш король."),

    ("Ведьмы прекрасны.",
     "Не спеши брать факел."),
]


def _examples_as_pairs():

    return "\n".join(
        f"«{advice}» → «{reply}»"
        for advice, reply in EXAMPLE_PAIRS
    )


# =====================================================
# РАСПРЕДЕЛЕНИЕ ТЕМ 60 / 40
# =====================================================

CREATURE_TOPICS = [
    "драконы",
    "рыцари",
    "торговцы",
    "светлые маги",
    "тёмные маги",
    "тролли",
    "дварфы",
    "гномы",
    "эльфы",
    "ведьмаки",
    "старые ведьмы",
    "прекрасные ведьмы",
    "прекрасные эльфийки",
    "прекрасные дриады",
    "духи",
    "лешие",
    "мудрые деревья",
    "пркрасные сирены",
    "прекрасные русалки",
    "короли",
    "шуты",
    "принцессы",
    "поэты",
    "художники",
    "работяги и ремеслинники",
    "крампусы",
    "орки",
    "черти",
    "демоны",
    "ангелы",
]

GENERAL_TOPICS = [
    "философия и смысл жизни",
    "исследование неизведанных земель",
    "древние артефакты и забытые реликвии",
    "мрачная фэнтезийная еда и напитки",
    "древние легенды и пророчества",
    "магия, проклятия и тайные знания",
    "космос и вселенная",
    "звёзды, луны и устройство мира",
    "заброшенные замки и древние руины",
    "путешествия и приключения",
    "смерть, судьба и течение времени",
]


def choose_advice_topic():

    if random.random() < 0.40:
        return random.choice(CREATURE_TOPICS)

    return random.choice(GENERAL_TOPICS)


# =====================================================
# ГЕНЕРАЦИЯ ОТВЕТОВ
# =====================================================

async def generate_advice_reply(advice: str) -> str:

    if not advice or not advice.strip():
        raise ValueError("Нельзя создавать ответ на пустой совет")

    prompt = f"""
Ты создаёшь короткую вторую реплику для DailyWisdom.

Ниже примеры: слева исходная фраза, справа ответная реплика.

{_examples_as_pairs()}

Напиши одну новую реплику к фразе ниже.

Она должна дополнять исходную фразу, а не пересказывать её.

СТИЛИСТИКА:

- Тёмное фэнтези и атмосфера древнего мира.
- Средневековые королевства, замки, леса, горы,
  таверны, руины, магия, чудовища и легенды.
- Сохраняй краткость и интонацию примеров.
- Допускаются мудрость, загадочность и редкая сухая ирония.
- Не пытайся специально шутить.
- Не используй современные реалии, мемы, офисы,
  котов как интернет-мемы, смартфоны и бытовуху.
- Не превращай каждую реплику в предупреждение.
- Не добавляй драконов, если они не подходят к исходной фразе.

Верни только саму реплику.

Без заголовков, меток, кавычек, нумерации и пояснений.
Не пиши слова «СОВЕТ» или «ОТВЕТ».

Максимум 120 символов.

Исходная фраза:
{advice}
"""

    for attempt in range(3):

        try:
            result = await generate_gemini(
                prompt,
                temperature=0.9
            )

        except RuntimeError as error:

            print(
                "DailyWisdom: ошибка генерации ответа: "
                f"{error}. Попытка {attempt + 1}/3."
            )

            continue

        result = _clean_generated_text(
            result,
            expected_label="ОТВЕТ"
        )

        has_label = bool(
            ROLE_LABEL_RE.search(result)
            or re.search(
                r"(?i)\b(?:СОВЕТ|ОТВЕТ)\s*:",
                result
            )
        )

        if (
            result
            and len(result) <= MAX_REPLY_LENGTH
            and not has_label
        ):
            return result

        print(
            "DailyWisdom: ответ пустой, слишком длинный "
            "или содержит метку. "
            f"Попытка {attempt + 1}/3."
        )

        prompt += """
Предыдущий вариант не подошёл.
Создай новую реплику без любых заголовков и меток.
"""

    raise RuntimeError(
        "Не удалось получить корректный ответ Gemini"
    )


# =====================================================
# ГЕНЕРАЦИЯ СОВЕТОВ DAILYWISDOM
# =====================================================

async def generate_daily_advice(
    category: str = None,
    recent_texts: list | None = None
) -> str:
    """
    Создаёт один новый текст в стиле тёмного фэнтези.

    category оставлен для совместимости с main.py.
    """

    recent = [
        item.strip()
        for item in (recent_texts or [])
        if isinstance(item, str) and item.strip()
    ][-40:]

    recent_block = "\n".join(
        f"- {item}" for item in recent[-20:]
    )

    topic = choose_advice_topic()

    prompt = f"""
Ты пишешь короткие тексты для DailyWisdom.

ТВОЯ СТИЛИСТИКА:

Тёмное фэнтези, древний мир, средневековая атмосфера,
мистика, странствия, легенды, опасности и мудрость.

Ориентируйся на настроение, краткость и подачу примеров:

{_examples_as_pairs()}

Примеры задают интонацию, но не являются шаблонами.
Не копируй их дословно и не повторяй формулировки.

ТЕМА ЭТОГО ТЕКСТА:
{topic}

ОБЯЗАТЕЛЬНЫЕ ПРАВИЛА:

1. Если выбрана тема существа, расы или персонажа,
   это существо, раса или персонаж должны быть ЯВНО названы
   в самом тексте совета либо однозначно обозначены
   узнаваемым названием. Одной атмосферы, косвенных намёков,
   описаний шагов, теней, оружия, башен, костей или шрамов
   недостаточно. Совет должен быть именно о выбранной теме,
   а не просто содержать фэнтезийный антураж.
   Если выбранная тема не получается естественно и явно
   вписать в текст, сгенерируй другой вариант.

2. Не своди всё к драконам.
   Следуй выбранной теме и не подменяй её другими существами.

3. Не обязательно каждый раз давать прямой совет.
   Допускаются наблюдения, утверждения, загадочные мысли,
   короткие истины и необычные фразы.

4. Сохраняй атмосферу старого фэнтезийного мира:
   таверны, трактиры, замки, леса, горы, подземелья,
   древние дороги, руины, алтари, магия, чудовища,
   торговые караваны, королевства и забытые боги.

5. Юмор не является целью генерации.
   Не пытайся специально шутить в каждом тексте.
   Допускается редкая сухая ирония, если она естественна.

6. Никакой современной бытовухи:
   никаких офисов, котов как интернет-мемов,
   печенек, смартфонов, социальных сетей,
   современных профессий, миллениальских шуток
   и реалий нашего времени.

7. Не превращай каждый текст в предупреждение.
   Избегай постоянных конструкций «Остерегайся»,
   «Береги», «Опасайся» и подобных.

8. Не делай каждый текст чрезмерно магическим.
   Иногда достаточно мысли о путешествии,
   торговце, старом мече или кружке эля.

9. Не используй современный сленг.
   Язык должен соответствовать атмосфере фэнтезийного мира.

10. Не повторяй недавние тексты и их начала.

11. Не вставляй в текст служебные подписи,
    названия полей или обозначения частей примеров.

НЕДАВНИЕ ТЕКСТЫ:
{recent_block if recent_block else "(пока нет)"}

Верни только один новый самостоятельный текст.

Без заголовков, меток, слов «СОВЕТ» и «ОТВЕТ»,
ответных реплик, кавычек, нумерации и пояснений.

Максимум 120 символов.
"""

    for attempt in range(5):

        try:
            result = await generate_gemini(
                prompt,
                temperature=0.95
            )

        except RuntimeError as error:

            print(
                "DailyWisdom: ошибка генерации совета: "
                f"{error}. Попытка {attempt + 1}/5."
            )

            continue

        result = _clean_generated_text(
            result,
            expected_label="СОВЕТ"
        )

        valid, reason = validate_advice_style(
            result,
            recent_texts=recent
        )

        if valid:
            return result

        print(
            "DailyWisdom: совет отклонён: "
            f"{reason}. Попытка {attempt + 1}/5."
        )

        prompt += f"""
Предыдущая попытка была отклонена: {reason}.

Создай совершенно новый текст на тему «{topic}».
Сохрани атмосферу тёмного фэнтези.
Не используй метки, современные реалии и повторяющиеся начала.
Не начинай с предупреждения.
"""

    raise RuntimeError(
        "Gemini не смогла создать корректный совет"
    )
