
import asyncio
import json
import os

from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi import FastAPI, Form
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, RedirectResponse, JSONResponse


from database import (
    get_connection,
    get_pg_connection,
    init_db,
    save_quote,
    get_hourly_quote,
    save_hourly_quote,
    get_quote_archive,
    save_advice,
    get_advice_archive,
    get_advice_count,
    normalize_advice_text,
    get_sources,
    get_source,
    add_source as db_add_source,
    toggle_source as db_toggle_source,
)


from sources.drivebird import get_random_quote
from sources.advice_slip import (
    get_random_advice as get_random_slip_advice
)

from translation import (
    translate_to_russian,
    translate_author_to_russian,
    generate_advice_reply,
)


# =====================================================
# НАСТРОЙКИ
# =====================================================

app = FastAPI(
    title="DailyWisdom API",
    version="2.0.0"
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["GET", "OPTIONS"],
    allow_headers=["*"],
)

IS_RENDER = os.getenv("RENDER", "").lower() == "true"

ADMIN_ENABLED = os.getenv(
    "ADMIN_ENABLED",
    "0" if IS_RENDER else "1"
) == "1"

KYIV = ZoneInfo("Europe/Kyiv")

ADVICE_TARGET = 720

# Интервал между попытками получения советов.
ADVICE_COLLECT_INTERVAL = int(
    os.getenv("ADVICE_COLLECT_INTERVAL", "10")
)

ARCHIVE_PATH = Path(__file__).parent / "quotes_archive.json"

scheduler_task = None
advice_scheduler_task = None

advice_collection_lock = asyncio.Lock()


# =====================================================
# ЗАЩИТА АДМИНКИ
# =====================================================

@app.middleware("http")
async def protect_admin(request, call_next):

    if (
        request.url.path == "/admin"
        or request.url.path.startswith("/admin/")
    ):

        if not ADMIN_ENABLED:
            return JSONResponse(
                {"detail": "Not Found"},
                status_code=404
            )

    return await call_next(request)


# =====================================================
# ИНИЦИАЛИЗАЦИЯ БАЗЫ
# =====================================================

init_db()


# =====================================================
# СТАРАЯ СИСТЕМА ЦИТАТ
# =====================================================

def get_hour_key():

    now = datetime.now(KYIV)

    return now.strftime("%Y-%m-%dT%H:00%z")


async def refresh_hourly_quote():

    hour_key = get_hour_key()

    existing = get_hourly_quote(hour_key)

    if existing:
        return

    sources = get_sources()

    source = next(
        (
            item for item in sources
            if item["enabled"] == 1
            and item["source_type"] == "json"
        ),
        None
    )

    if source is None:
        print("DailyWisdom: нет активного источника цитат")
        return

    try:

        quote = await get_random_quote(source["api_url"])

        if not quote or not quote.get("text"):
            raise RuntimeError("Источник не вернул цитату")

        original_text = (
            quote.get("original_text")
            or quote["text"]
        )

        if quote.get("language") == "en":

            quote["text"] = await translate_to_russian(
                original_text
            )

            if quote.get("author"):

                try:
                    quote["author"] = (
                        await translate_author_to_russian(
                            quote["author"]
                        )
                    )

                except Exception as error:
                    print(
                        "DailyWisdom: ошибка перевода автора:",
                        error
                    )

        elif quote.get("language") != "ru":

            raise RuntimeError(
                "Неподдерживаемый язык цитаты"
            )

        quote["original_text"] = original_text

        quote_id, is_new = save_quote(
            quote,
            source["id"]
        )

        saved_id = save_hourly_quote(
            hour_key,
            quote_id
        )

        print(
            f"DailyWisdom: цитата обновлена. "
            f"Hour: {hour_key}, ID: {saved_id}"
        )

    except Exception as error:

        print(
            "DailyWisdom: ошибка обновления цитаты:",
            error
        )


async def hourly_scheduler():

    await refresh_hourly_quote()

    while True:

        now = datetime.now(KYIV)

        next_hour = (
            now.replace(
                minute=0,
                second=0,
                microsecond=0
            )
            + timedelta(hours=1)
        )

        delay = (next_hour - now).total_seconds()

        await asyncio.sleep(delay)

        await refresh_hourly_quote()


# =====================================================
# СИСТЕМА СОВЕТОВ ADVICE SLIP
# =====================================================

async def collect_one_advice():

    async with advice_collection_lock:

        current_count = get_advice_count()

        if current_count >= ADVICE_TARGET:
            print(
                "DailyWisdom: архив уже заполнен:",
                current_count
            )
            return

        try:
            # 1. Получаем случайный совет из Advice Slip.
            slip = await get_random_slip_advice()

            original_text = slip["advice"].strip()
            external_id = f"advice-slip:{slip['id']}"

            if not original_text:
                raise RuntimeError("Advice Slip вернул пустой совет")

            # 2. Проверяем ID непосредственно в Neon.
            # Советы хранятся в PostgreSQL, не в SQLite.
            with get_pg_connection() as db:
                existing = db.execute(
                    """
                    SELECT id
                    FROM advice
                    WHERE external_id = %s
                    LIMIT 1
                    """,
                    (external_id,)
                ).fetchone()

            if existing:
                print(
                    "DailyWisdom: повтор Advice Slip пропущен. "
                    f"Внешний ID: {external_id}, "
                    f"ID в базе: {existing['id']}"
                )
                return

            # 3. Переводим оригинальный английский совет на русский.
            translated_text = await translate_to_russian(
                original_text
            )

            if not translated_text or not translated_text.strip():
                raise RuntimeError("Gemini вернул пустой перевод")

            translated_text = translated_text.strip()

            # 4. Генерируем комичный ответ уже к русскому переводу.
            try:
                reply = await generate_advice_reply(
                    translated_text
                )
                reply = reply.strip() if reply else "Совет"
            except Exception as error:
                print(
                    "DailyWisdom: ошибка генерации ответа Gemini:",
                    repr(error)
                )
                reply = "Совет"

            # 5. Сохраняем в Neon.
            # save_advice дополнительно защищает от одинакового
            # нормализованного текста, даже если у него другой Slip ID.
            advice_id, is_new = save_advice(
                {
                    "external_id": external_id,
                    "text": translated_text,
                    "reply": reply or "Совет",
                    "source_url": (
                        "https://api.adviceslip.com/advice/"
                        f"{slip['id']}"
                    )
                }
            )

            if is_new:
                new_count = get_advice_count()

                print(
                    "DailyWisdom: новый совет сохранён! "
                    f"Slip ID: {slip['id']}, "
                    f"DB ID: {advice_id}, "
                    f"Всего: {new_count}/{ADVICE_TARGET}"
                )
            else:
                print(
                    "DailyWisdom: совет уже есть в Neon, "
                    f"Slip ID: {slip['id']}"
                )

        except Exception as error:
            print(
                "DailyWisdom: ошибка получения/сохранения совета:",
                repr(error)
            )


async def advice_scheduler():

    print("DailyWisdom: запуск сбора советов из Advice Slip")

    while True:

        current_count = get_advice_count()

        if current_count >= ADVICE_TARGET:
            print(
                "DailyWisdom: сбор завершён! "
                f"Получено {current_count} советов."
            )
            return

        await collect_one_advice()

        current_count = get_advice_count()

        if current_count >= ADVICE_TARGET:
            print(
                "DailyWisdom: архив из 720 советов готов!"
            )
            return

        await asyncio.sleep(ADVICE_COLLECT_INTERVAL)


# =====================================================
# ЗАПУСК И ОСТАНОВКА ФОНОВЫХ ЗАДАЧ
# =====================================================

@app.on_event("startup")
async def start_scheduler():

    global scheduler_task
    global advice_scheduler_task

    if os.getenv(
        "RUN_HOURLY_SCHEDULER",
        "1"
    ) == "1":

        scheduler_task = asyncio.create_task(
            hourly_scheduler()
        )

        print(
            "DailyWisdom: hourly scheduler started"
        )

    if os.getenv(
        "RUN_ADVICE_SCHEDULER",
        "1"
    ) == "1":

        advice_scheduler_task = asyncio.create_task(
            advice_scheduler()
        )

        print(
            "DailyWisdom: advice scheduler started"
        )


@app.on_event("shutdown")
async def stop_scheduler():

    global scheduler_task
    global advice_scheduler_task

    for task in (
        scheduler_task,
        advice_scheduler_task
    ):

        if task:

            task.cancel()

            try:
                await task

            except asyncio.CancelledError:
                pass


# =====================================================
# ГЛАВНАЯ СТРАНИЦА
# =====================================================

@app.get("/")
async def home():

    return {
        "name": "DailyWisdom",
        "status": "running"
    }


# =====================================================
# API СТАРОЙ СИСТЕМЫ ЦИТАТ
# =====================================================

@app.get("/api/quote/today")
async def today_quote():

    hour_key = get_hour_key()

    quote = get_hourly_quote(hour_key)

    if quote:

        return {
            "status": "ok",
            "hour": hour_key,
            "quote": dict(quote)
        }

    return {
        "status": "error",
        "message": "Цитата пока не найдена"
    }


@app.get("/api/quotes/archive")
async def quotes_archive():

    if not ARCHIVE_PATH.exists():

        return {
            "status": "error",
            "message": "Archive not found"
        }

    with ARCHIVE_PATH.open(
        "r",
        encoding="utf-8"
    ) as file:

        archive = json.load(file)

    if (
        archive.get("count") != 720
        or len(archive.get("quotes", [])) != 720
        or not archive.get("complete")
    ):

        return {
            "status": "error",
            "message": "Archive is incomplete"
        }

    return archive


# =====================================================
# API НОВОЙ СИСТЕМЫ СОВЕТОВ
# =====================================================

@app.get("/api/advice/status")
async def advice_status():

    count = get_advice_count()

    return {
        "status": "complete" if count >= ADVICE_TARGET else "collecting",
        "count": count,
        "target": ADVICE_TARGET,
        "complete": count >= ADVICE_TARGET
    }


@app.get("/api/advice/archive")
async def advice_archive():

    count = get_advice_count()

    if count < ADVICE_TARGET:

        return JSONResponse(
            {
                "status": "error",
                "message": "Archive is incomplete",
                "count": count,
                "required": ADVICE_TARGET,
                "complete": False
            },
            status_code=503
        )

    advices = get_advice_archive(ADVICE_TARGET)

    if len(advices) != ADVICE_TARGET:

        return JSONResponse(
            {
                "status": "error",
                "message": "Archive is incomplete",
                "count": len(advices),
                "required": ADVICE_TARGET,
                "complete": False
            },
            status_code=503
        )

    return {
        "count": ADVICE_TARGET,
        "complete": True,
        "advices": [
            {
                "id": advice["id"],
                "text": advice["text"],
                "reply": advice["reply"]
            }
            for advice in advices
        ]
    }


# =====================================================
# АДМИНКА
# =====================================================

@app.get("/admin", response_class=HTMLResponse)
async def admin():

    sources = get_sources()

    rows = ""

    for source in sources:

        status = (
            "Включён"
            if source["enabled"]
            else "Отключён"
        )

        rows += f"""
        <tr>
            <td>{source['id']}</td>
            <td>{source['name']}</td>
            <td>{source['source_type']}</td>
            <td>{source['language']}</td>
            <td>{status}</td>
            <td>
                <a href="/admin/sources/{source['id']}/toggle">
                    Переключить
                </a>
                |
                <a href="/admin/sources/{source['id']}/test">
                    Проверить
                </a>
            </td>
        </tr>
        """

    advice_count = get_advice_count()

    return f"""
    <!DOCTYPE html>
    <html lang="ru">
    <head>
        <meta charset="UTF-8">
        <title>DailyWisdom Admin</title>
        <style>
            body {{
                font-family: Arial;
                max-width: 1000px;
                margin: 40px auto;
                padding: 20px;
            }}

            input, select, button {{
                padding: 10px;
                margin: 5px;
            }}

            table {{
                width: 100%;
                border-collapse: collapse;
            }}

            td, th {{
                border: 1px solid #ddd;
                padding: 10px;
            }}

            th {{
                background: #eee;
            }}
        </style>
    </head>

    <body>

        <h1>DailyWisdom</h1>

        <h2>Система советов Advice Slip</h2>

        <p>
            Собрано советов:
            <b>{advice_count}/{ADVICE_TARGET}</b>
        </p>

        <p>
            Статус:
            <b>
                {"Архив готов" if advice_count >= ADVICE_TARGET else "Сбор продолжается"}
            </b>
        </p>

        <p>
            <a href="/api/advice/status">
                Посмотреть статус API
            </a>
        </p>

        <h2>Добавить источник цитат</h2>

        <form method="post" action="/admin/sources/add">

            <input
                name="name"
                placeholder="Название"
                required
            >

            <input
                name="api_url"
                placeholder="URL API"
                required
            >

            <select name="source_type">
                <option value="json">JSON API</option>
                <option value="mediawiki">MediaWiki API</option>
            </select>

            <select name="language">
                <option value="ru">Русский</option>
                <option value="en">Английский</option>
            </select>

            <button type="submit">
                Добавить
            </button>

        </form>

        <h2>Источники цитат</h2>

        <table>

            <tr>
                <th>ID</th>
                <th>Название</th>
                <th>Тип</th>
                <th>Язык</th>
                <th>Статус</th>
                <th>Действие</th>
            </tr>

            {rows}

        </table>

        <p>
            <a href="/admin/quotes">
                Посмотреть сохранённые цитаты
            </a>
        </p>

    </body>
    </html>
    """


# =====================================================
# УПРАВЛЕНИЕ ИСТОЧНИКАМИ
# =====================================================

@app.post("/admin/sources/add")
async def add_source(
    name: str = Form(...),
    api_url: str = Form(...),
    source_type: str = Form(...),
    language: str = Form(...)
):

    db_add_source(
        name=name,
        api_url=api_url,
        source_type=source_type,
        language=language
    )

    return RedirectResponse(
        "/admin",
        status_code=303
    )


@app.get("/admin/sources/{source_id}/toggle")
async def toggle_source(source_id: int):

    db_toggle_source(source_id)

    return RedirectResponse(
        "/admin",
        status_code=303
    )


# =====================================================
# ПРОВЕРКА СТАРЫХ ИСТОЧНИКОВ
# =====================================================

@app.get("/admin/sources/{source_id}/test")
async def test_source(source_id: int):

    source = get_source(source_id)

    if source is None:

        return {
            "success": False,
            "error": "Источник не найден"
        }

    if source["source_type"] != "json":

        return {
            "success": False,
            "error": "Для этого типа источника пока нет адаптера"
        }

    try:

        quote = await get_random_quote(
            source["api_url"]
        )

        if not quote or not quote.get("text"):

            return {
                "success": False,
                "error": "Источник не вернул цитату"
            }

        original_text = (
            quote.get("original_text")
            or quote["text"]
        )

        translation_status = "not_needed"
        translation_error = None
        author_translation_error = None

        if quote.get("language") == "en":

            try:

                quote["text"] = await translate_to_russian(
                    original_text
                )

                translation_status = "translated"

            except Exception as error:

                quote["text"] = original_text
                translation_status = "failed"
                translation_error = str(error)

            if quote.get("author"):

                original_author = quote["author"]

                try:

                    quote["author"] = (
                        await translate_author_to_russian(
                            original_author
                        )
                    )

                except Exception as error:

                    quote["author"] = original_author
                    author_translation_error = str(error)

        elif quote.get("language") != "ru":

            return {
                "success": False,
                "error": "Неподдерживаемый язык цитаты"
            }

        quote["original_text"] = original_text

        quote_id, is_new = save_quote(
            quote,
            source_id
        )

        return {
            "success": True,
            "source": source["name"],
            "saved": is_new,
            "database_id": quote_id,
            "translation_status": translation_status,
            "translation_error": translation_error,
            "author_translation_error": author_translation_error,
            "quote": quote
        }

    except Exception as error:

        return {
            "success": False,
            "error": str(error)
        }


@app.get(
    "/admin/sources/{source_id}/test-page",
    response_class=HTMLResponse
)
async def test_source_page(source_id: int):

    source = get_source(source_id)

    if source is None:

        return HTMLResponse(
            "Источник не найден",
            status_code=404
        )

    return RedirectResponse(
        f"/admin/sources/{source_id}/test",
        status_code=303
    )


# =====================================================
# СПИСОК СТАРЫХ ЦИТАТ
# =====================================================

@app.get("/admin/quotes", response_class=HTMLResponse)
async def admin_quotes():

    with get_connection() as db:

        quotes = db.execute(
            """
            SELECT
                quotes.*,
                sources.name AS source_name
            FROM quotes
            LEFT JOIN sources
                ON quotes.source_id = sources.id
            ORDER BY quotes.id DESC
            """
        ).fetchall()

    rows = ""

    for quote in quotes:

        rows += f"""
        <tr>
            <td>{quote['id']}</td>
            <td>{quote['text']}</td>
            <td>{quote['author'] or 'Неизвестен'}</td>
            <td>{quote['language']}</td>
            <td>{quote['source_name'] or 'Неизвестен'}</td>
        </tr>
        """

    return f"""
    <!DOCTYPE html>
    <html lang="ru">

    <head>
        <meta charset="UTF-8">

        <title>DailyWisdom — Цитаты</title>

        <style>
            body {{
                font-family: Arial;
                max-width: 1100px;
                margin: 40px auto;
                padding: 20px;
            }}

            table {{
                width: 100%;
                border-collapse: collapse;
            }}

            td, th {{
                border: 1px solid #ddd;
                padding: 12px;
            }}

            th {{
                background: #eee;
            }}
        </style>
    </head>

    <body>

        <h1>Сохранённые цитаты</h1>

        <p>Всего цитат: {len(quotes)}</p>

        <p>
            <a href="/admin">
                ← Назад к источникам
            </a>
        </p>

        <table>

            <tr>
                <th>ID</th>
                <th>Цитата</th>
                <th>Автор</th>
                <th>Язык</th>
                <th>Источник</th>
            </tr>

            {rows}

        </table>

    </body>
    </html>
    """
