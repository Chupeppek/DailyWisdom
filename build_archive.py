import asyncio
import json
import os
from pathlib import Path

from database import (
    get_connection,
    get_quote_archive,
    init_db,
    save_quote,
)
from sources.drivebird import get_random_quotes
from translation import translate_quotes_batch


TARGET_QUOTES = 720
FETCH_SIZE = 50
TRANSLATION_BATCH_SIZE = 20
DRIVEBIRD_DELAY = 2
GEMINI_DELAY = 5
DRIVEBIRD_API_URL = os.getenv(
    "DRIVEBIRD_API_URL",
    "https://www.drivebird.com/api/quotes/random?topic=wisdom",
)
ARCHIVE_PATH = Path(__file__).parent / "quotes_archive.json"


def get_drivebird_source():
    with get_connection() as db:
        source = db.execute(
            """
            SELECT id, name, api_url
            FROM sources
            WHERE enabled = 1
              AND lower(name) LIKE '%drivebird%'
            LIMIT 1
            """
        ).fetchone()

        if source:
            return dict(source)

        cursor = db.execute(
            """
            INSERT INTO sources (name, source_type, api_url, language, enabled)
            VALUES (?, 'json', ?, 'en', 1)
            """,
            ("DriveBird Quotes", DRIVEBIRD_API_URL),
        )
        source_id = cursor.lastrowid

        return {
            "id": source_id,
            "name": "DriveBird Quotes",
            "api_url": DRIVEBIRD_API_URL,
        }


def get_saved_ids(source_id):
    with get_connection() as db:
        rows = db.execute(
            """
            SELECT DISTINCT external_id
            FROM quotes
            WHERE source_id = ?
              AND external_id IS NOT NULL
            """,
            (source_id,)
        ).fetchall()

    return {row["external_id"] for row in rows}


async def translate_and_save(batch, source_id, saved_ids):
    if not batch:
        return 0

    translations = None

    for attempt in range(1, 8):
        try:
            print(f"\nGemini: переводим пакет из {len(batch)} цитат...")
            translations = await translate_quotes_batch([
                {"text": quote["text"], "author": quote["author"]}
                for quote in batch
            ])
            break
        except Exception as error:
            print(f"Ошибка Gemini (попытка {attempt}/7): {error}")
            if attempt == 7:
                raise
            delay = min(15 * (2 ** (attempt - 1)), 180)
            print(f"Повторная попытка через {delay} секунд...")
            await asyncio.sleep(delay)

    if translations is None or len(translations) != len(batch):
        raise RuntimeError("Количество переводов не совпадает с пакетом")

    saved = 0

    for original, translated in zip(batch, translations):
        external_id = str(original["external_id"])

        if external_id in saved_ids:
            continue

        quote = {
            "external_id": external_id,
            "text": translated["text"],
            "original_text": original["text"],
            "author": translated["author"],
            "language": "ru",
            "source_url": original.get("source_url"),
        }

        save_quote(quote, source_id)
        saved_ids.add(external_id)
        saved += 1

    print(f"Сохранено в базе: {saved}")
    await asyncio.sleep(GEMINI_DELAY)
    return saved


def export_archive():
    quotes = get_quote_archive(limit=TARGET_QUOTES)

    if len(quotes) != TARGET_QUOTES:
        raise RuntimeError(
            f"Архив не будет опубликован: найдено {len(quotes)} "
            f"из {TARGET_QUOTES} цитат."
        )

    archive = {
        "status": "ok",
        "requested_days": 30,
        "hours_per_day": 24,
        "requested_quotes": TARGET_QUOTES,
        "count": len(quotes),
        "complete": True,
        "quotes": quotes,
    }

    temporary_path = ARCHIVE_PATH.with_suffix(".json.tmp")
    temporary_path.write_text(
        json.dumps(archive, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    temporary_path.replace(ARCHIVE_PATH)
    print(f"Новый архив опубликован локально: {len(quotes)} цитат.")


async def main():
    init_db()
    source = get_drivebird_source()
    source_id = source["id"]
    api_url = source["api_url"]
    saved_ids = get_saved_ids(source_id)

    print("=" * 45)
    print("DAILYWISDOM — BUILD FRESH ARCHIVE")
    print("=" * 45)
    print(f"Источник: {source['name']}")
    print(f"Уже сохранено в этом запуске: {len(saved_ids)}")
    print(f"Цель: {TARGET_QUOTES}")
    print("=" * 45)

    pending = []
    saved_this_run = 0
    seen_ids = set(saved_ids)
    request_count = 0
    empty_batches = 0
    max_requests = 100

    while (
        len(saved_ids) < TARGET_QUOTES
        and request_count < max_requests
        and empty_batches < 12
    ):
        request_count += 1
        print(
            f"\nDriveBird: запрос {request_count}, "
            f"в базе {len(saved_ids)}/{TARGET_QUOTES}"
        )

        try:
            quotes = await get_random_quotes(api_url, count=FETCH_SIZE)
        except Exception as error:
            print(f"Ошибка DriveBird: {error}")
            await asyncio.sleep(15)
            continue

        new_quotes = []
        for quote in quotes:
            external_id = str(quote.get("external_id", "")).strip()
            text = quote.get("text", "")

            if not external_id or external_id in seen_ids:
                continue
            if not isinstance(text, str) or not text.strip():
                continue

            quote["external_id"] = external_id
            seen_ids.add(external_id)
            new_quotes.append(quote)

        print(f"Новых уникальных цитат: {len(new_quotes)}")

        if not new_quotes:
            empty_batches += 1
            await asyncio.sleep(DRIVEBIRD_DELAY)
            continue

        empty_batches = 0
        pending.extend(new_quotes)

        while (
            len(pending) >= TRANSLATION_BATCH_SIZE
            and len(saved_ids) < TARGET_QUOTES
        ):
            batch = pending[:TRANSLATION_BATCH_SIZE]
            pending = pending[TRANSLATION_BATCH_SIZE:]
            batch = batch[:TARGET_QUOTES - len(saved_ids)]

            saved = await translate_and_save(batch, source_id, saved_ids)
            saved_this_run += saved
            print(f"Общий прогресс: {len(saved_ids)}/{TARGET_QUOTES}")

        await asyncio.sleep(DRIVEBIRD_DELAY)

    if pending and len(saved_ids) < TARGET_QUOTES:
        batch = pending[:TARGET_QUOTES - len(saved_ids)]
        saved = await translate_and_save(batch, source_id, saved_ids)
        saved_this_run += saved

    print("\n" + "=" * 45)
    print("СБОР ЗАВЕРШЁН")
    print(f"Всего в базе: {len(saved_ids)}/{TARGET_QUOTES}")
    print(f"Добавлено за запуск: {saved_this_run}")
    print("=" * 45)

    if len(saved_ids) != TARGET_QUOTES:
        raise RuntimeError(
            "Не удалось собрать полный архив. "
            "Существующий quotes_archive.json оставлен без изменений."
        )

    export_archive()


if __name__ == "__main__":
    asyncio.run(main())
