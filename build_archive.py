
import asyncio

from database import get_connection, save_quote
from sources.drivebird import get_random_quotes
from translation import translate_quotes_batch


TARGET_QUOTES = 720
FETCH_SIZE = 50
TRANSLATION_BATCH_SIZE = 20

# Пауза между запросами к DriveBird.
DRIVEBIRD_DELAY = 2

# Пауза между запросами к Gemini.
GEMINI_DELAY = 5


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

    if not source:
        raise RuntimeError(
            "Не найден включённый источник DriveBird в таблице sources"
        )

    return dict(source)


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
            print(
                f"\nGemini: переводим пакет из {len(batch)} цитат..."
            )

            translations = await translate_quotes_batch([
                {
                    "text": quote["text"],
                    "author": quote["author"]
                }
                for quote in batch
            ])

            break

        except Exception as error:
            print(
                f"Ошибка Gemini (попытка {attempt}/7): {error}"
            )

            if attempt == 7:
                raise

            delay = min(15 * (2 ** (attempt - 1)), 180)

            print(f"Повторная попытка через {delay} секунд...")
            await asyncio.sleep(delay)

    if translations is None or len(translations) != len(batch):
        raise RuntimeError("Количество переводов не совпадает с пакетом")

    saved = 0

    for original, translated in zip(batch, translations):
        external_id = original["external_id"]

        if external_id in saved_ids:
            continue

        quote = {
            "external_id": external_id,
            "text": translated["text"],
            "original_text": original["text"],
            "author": translated["author"],
            "language": "en",
            "source_url": original.get("source_url")
        }

        save_quote(quote, source_id)
        saved_ids.add(external_id)
        saved += 1

    print(f"Сохранено в базе: {saved}")

    await asyncio.sleep(GEMINI_DELAY)

    return saved



async def main():
    source = get_drivebird_source()
    source_id = source["id"]
    api_url = source["api_url"]

    saved_ids = get_saved_ids(source_id)

    print("=" * 45)
    print("DAILYWISDOM — BUILD ARCHIVE")
    print("=" * 45)
    print(f"Источник: {source['name']}")
    print(f"Уже сохранено: {len(saved_ids)}")
    print(f"Цель: {TARGET_QUOTES}")
    print("=" * 45)

    if len(saved_ids) >= TARGET_QUOTES:
        print("Библиотека уже заполнена!")
        return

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
            quotes = await get_random_quotes(
                api_url,
                count=FETCH_SIZE
            )

        except Exception as error:
            print(f"Ошибка DriveBird: {error}")
            await asyncio.sleep(15)
            continue

        new_quotes = []

        for quote in quotes:
            external_id = quote.get("external_id")

            if not external_id:
                continue

            if external_id in seen_ids:
                continue

            if not quote.get("text", "").strip():
                continue

            seen_ids.add(external_id)
            new_quotes.append(quote)

        print(f"Новых уникальных цитат: {len(new_quotes)}")

        if not new_quotes:
            empty_batches += 1
            await asyncio.sleep(DRIVEBIRD_DELAY)
            continue

        empty_batches = 0
        pending.extend(new_quotes)

        # Переводим полные пакеты по 20 записей.
        while (
            len(pending) >= TRANSLATION_BATCH_SIZE
            and len(saved_ids) < TARGET_QUOTES
        ):
            batch = pending[:TRANSLATION_BATCH_SIZE]
            pending = pending[TRANSLATION_BATCH_SIZE:]

            remaining = TARGET_QUOTES - len(saved_ids)
            batch = batch[:remaining]

            saved = await translate_and_save(
                batch,
                source_id,
                saved_ids
            )

            saved_this_run += saved

            print(
                f"Общий прогресс: "
                f"{len(saved_ids)}/{TARGET_QUOTES}"
            )

        await asyncio.sleep(DRIVEBIRD_DELAY)

    # Сохраняем последний неполный пакет.
    if pending and len(saved_ids) < TARGET_QUOTES:
        remaining = TARGET_QUOTES - len(saved_ids)
        batch = pending[:remaining]

        saved = await translate_and_save(
            batch,
            source_id,
            saved_ids
        )

        saved_this_run += saved

    print("\n" + "=" * 45)
    print("ЗАГРУЗКА ЗАВЕРШЕНА")
    print(f"Всего в базе: {len(saved_ids)}/{TARGET_QUOTES}")
    print(f"Добавлено за запуск: {saved_this_run}")
    print("=" * 45)

    if len(saved_ids) < TARGET_QUOTES:
        print(
            "Библиотека пока неполная. "
            "Можно запустить скрипт повторно."
        )
    else:
        print("Все 720 цитат успешно сохранены!")


if __name__ == "__main__":
    asyncio.run(main())
