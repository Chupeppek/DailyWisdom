
import asyncio
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import json
import os
from pathlib import Path
from fastapi.middleware.cors import CORSMiddleware

from fastapi import FastAPI, Form
from fastapi.responses import HTMLResponse, RedirectResponse, JSONResponse

from database import (
    get_connection,
    init_db,
    save_quote,
    get_hourly_quote,
    save_hourly_quote,
    get_quote_archive
)
from sources.drivebird import get_random_quote
from translation import translate_to_russian, translate_author_to_russian

app = FastAPI(
    title="DailyWisdom API",
    version="1.0.0"
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["GET", "OPTIONS"],
    allow_headers=["*"],
)

# На Render админка закрыта по умолчанию.
# Локально она доступна, если ADMIN_ENABLED не задан.
IS_RENDER = os.getenv("RENDER", "").lower() == "true"
ADMIN_ENABLED = os.getenv(
    "ADMIN_ENABLED",
    "0" if IS_RENDER else "1"
) == "1"


@app.middleware("http")
async def protect_admin(request, call_next):
    if request.url.path == "/admin" or request.url.path.startswith("/admin/"):
        if not ADMIN_ENABLED:
            return JSONResponse(
                {"detail": "Not Found"},
                status_code=404
            )

    return await call_next(request)


init_db()

KYIV = ZoneInfo("Europe/Kyiv")
scheduler_task = None


def get_hour_key():
    now = datetime.now(KYIV)
    return now.strftime("%Y-%m-%dT%H:00%z")


async def refresh_hourly_quote():
    hour_key = get_hour_key()

    # Если цитата на этот час уже есть — ничего не делаем.
    existing = get_hourly_quote(hour_key)

    if existing:
        return

    # Ищем активный JSON-источник.
    with get_connection() as db:
        source = db.execute(
            """
            SELECT * FROM sources
            WHERE enabled = 1 AND source_type = 'json'
            ORDER BY id ASC
            LIMIT 1
            """
        ).fetchone()

    if source is None:
        print("DailyWisdom: нет активного источника")
        return

    try:
        quote = await get_random_quote(source["api_url"])

        if not quote or not quote.get("text"):
            raise RuntimeError("Источник не вернул цитату")

        original_text = quote.get("original_text") or quote["text"]

        if quote.get("language") == "en":
            # Переводим саму цитату.
            quote["text"] = await translate_to_russian(original_text)

            # Отдельно транслитерируем имя автора.
            if quote.get("author"):
                try:
                    quote["author"] = await translate_author_to_russian(
                        quote["author"]
                    )
                except Exception as error:
                    print(
                        f"DailyWisdom: ошибка перевода автора: {error}"
                    )

        elif quote.get("language") != "ru":
            raise RuntimeError("Неподдерживаемый язык цитаты")

        quote["original_text"] = original_text

        quote_id, is_new = save_quote(quote, source["id"])
        saved_id = save_hourly_quote(hour_key, quote_id)

        print(
            f"DailyWisdom: цитата обновлена. "
            f"Hour: {hour_key}, ID: {saved_id}"
        )

    except Exception as error:
        print(f"DailyWisdom: ошибка обновления цитаты: {error}")


async def hourly_scheduler():
    # При запуске проверяем текущий час.
    await refresh_hourly_quote()

    while True:
        now = datetime.now(KYIV)

        next_hour = (
            now.replace(minute=0, second=0, microsecond=0)
            + timedelta(hours=1)
        )

        delay = (next_hour - now).total_seconds()

        await asyncio.sleep(delay)

        await refresh_hourly_quote()


@app.on_event("startup")
async def start_scheduler():
    global scheduler_task

    if os.getenv("RUN_HOURLY_SCHEDULER", "1") == "1":
        scheduler_task = asyncio.create_task(hourly_scheduler())
        print("DailyWisdom: hourly scheduler started")
    else:
        print("DailyWisdom: hourly scheduler disabled")


@app.on_event("shutdown")
async def stop_scheduler():
    if scheduler_task:
        scheduler_task.cancel()

        try:
            await scheduler_task
        except asyncio.CancelledError:
            pass


@app.get("/")
async def home():
    return {
        "name": "DailyWisdom",
        "status": "running"
    }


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


ARCHIVE_PATH = Path(__file__).parent / "quotes_archive.json"


@app.get("/api/quotes/archive")
async def quotes_archive():
    if not ARCHIVE_PATH.exists():
        return {
            "status": "error",
            "message": "Archive not found"
        }

    with ARCHIVE_PATH.open("r", encoding="utf-8") as file:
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

@app.get("/admin", response_class=HTMLResponse)
async def admin():
    with get_connection() as db:
        sources = db.execute(
            "SELECT * FROM sources ORDER BY id DESC"
        ).fetchall()

    rows = ""

    for source in sources:
        status = "Включён" if source["enabled"] else "Отключён"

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

    return f"""
    <!DOCTYPE html>
    <html lang="ru">
    <head>
        <meta charset="UTF-8">
        <title>DailyWisdom Admin</title>
        <style>
            body {{ font-family: Arial; max-width: 1000px;
                   margin: 40px auto; padding: 20px; }}
            input, select, button {{ padding: 10px; margin: 5px; }}
            table {{ width: 100%; border-collapse: collapse; }}
            td, th {{ border: 1px solid #ddd; padding: 10px; }}
            th {{ background: #eee; }}
        </style>
    </head>
    <body>
        <h1>DailyWisdom</h1>
        <h2>Добавить источник</h2>

        <form method="post" action="/admin/sources/add">
            <input name="name" placeholder="Название" required>
            <input name="api_url" placeholder="URL API" required>

            <select name="source_type">
                <option value="json">JSON API</option>
                <option value="mediawiki">MediaWiki API</option>
            </select>

            <select name="language">
                <option value="ru">Русский</option>
                <option value="en">Английский</option>
            </select>

            <button type="submit">Добавить</button>
        </form>

        <h2>Источники</h2>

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

        <p><a href="/admin/quotes">Посмотреть сохранённые цитаты</a></p>
    </body>
    </html>
    """


@app.post("/admin/sources/add")
async def add_source(
    name: str = Form(...),
    api_url: str = Form(...),
    source_type: str = Form(...),
    language: str = Form(...)
):
    with get_connection() as db:
        db.execute(
            """
            INSERT INTO sources
            (name, api_url, source_type, language)
            VALUES (?, ?, ?, ?)
            """,
            (name.strip(), api_url.strip(), source_type, language)
        )

    return RedirectResponse("/admin", status_code=303)


@app.get("/admin/sources/{source_id}/toggle")
async def toggle_source(source_id: int):
    with get_connection() as db:
        db.execute(
            """
            UPDATE sources
            SET enabled = CASE WHEN enabled = 1 THEN 0 ELSE 1 END
            WHERE id = ?
            """,
            (source_id,)
        )

    return RedirectResponse("/admin", status_code=303)


@app.get("/admin/sources/{source_id}/test")
async def test_source(source_id: int):
    with get_connection() as db:
        source = db.execute(
            "SELECT * FROM sources WHERE id = ?",
            (source_id,)
        ).fetchone()

    if source is None:
        return {"success": False, "error": "Источник не найден"}

    if source["source_type"] != "json":
        return {
            "success": False,
            "error": "Для этого типа источника пока нет адаптера"
        }

    try:
        quote = await get_random_quote(source["api_url"])

        if not quote or not quote.get("text"):
            return {
                "success": False,
                "error": "Источник не вернул цитату"
            }

        original_text = quote.get("original_text") or quote["text"]
        translation_status = "not_needed"
        translation_error = None
        author_translation_error = None

        if quote.get("language") == "en":
            try:
                quote["text"] = await translate_to_russian(original_text)
                translation_status = "translated"
            except Exception as error:
                quote["text"] = original_text
                translation_status = "failed"
                translation_error = str(error)

            # Ошибка транслитерации автора не отменяет перевод цитаты.
            if quote.get("author"):
                original_author = quote["author"]

                try:
                    quote["author"] = await translate_author_to_russian(
                        original_author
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

        quote_id, is_new = save_quote(quote, source_id)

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


@app.get("/admin/sources/{source_id}/test-page", response_class=HTMLResponse)
async def test_source_page(source_id: int):
    with get_connection() as db:
        source = db.execute(
            "SELECT id FROM sources WHERE id = ?",
            (source_id,)
        ).fetchone()

    if source is None:
        return HTMLResponse("Источник не найден", status_code=404)

    return RedirectResponse(
        f"/admin/sources/{source_id}/test",
        status_code=303
    )


@app.get("/admin/quotes", response_class=HTMLResponse)
async def admin_quotes():
    with get_connection() as db:
        quotes = db.execute("""
            SELECT
                quotes.*,
                sources.name AS source_name
            FROM quotes
            LEFT JOIN sources ON quotes.source_id = sources.id
            ORDER BY quotes.id DESC
        """).fetchall()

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
            body {{ font-family: Arial; max-width: 1100px;
                   margin: 40px auto; padding: 20px; }}
            table {{ width: 100%; border-collapse: collapse; }}
            td, th {{ border: 1px solid #ddd; padding: 12px; }}
            th {{ background: #eee; }}
        </style>
    </head>
    <body>
        <h1>Сохранённые цитаты</h1>
        <p>Всего цитат: {len(quotes)}</p>
        <p><a href="/admin">← Назад к источникам</a></p>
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
