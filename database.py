
import os
import sqlite3
import unicodedata
from pathlib import Path

import psycopg
from psycopg.rows import dict_row


DB_PATH = Path(__file__).parent / "data" / "dailywisdom.db"


# =====================================================
# SQLITE — СТАРАЯ СИСТЕМА ЦИТАТ
# =====================================================

def get_connection():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)

    connection = sqlite3.connect(DB_PATH)
    connection.row_factory = sqlite3.Row

    return connection


# =====================================================
# NEON — POSTGRESQL
# =====================================================

def get_pg_connection():
    database_url = os.getenv("DATABASE_URL")

    if not database_url:
        raise RuntimeError("DATABASE_URL не настроен в Render")

    return psycopg.connect(
        database_url,
        row_factory=dict_row
    )


# =====================================================
# НОРМАЛИЗАЦИЯ СОВЕТОВ
# =====================================================

def normalize_advice_text(text: str) -> str:
    text = unicodedata.normalize("NFC", text)
    text = text.casefold()

    return "".join(
        char for char in text
        if char.isalnum()
    )


# =====================================================
# SQLITE — ИНИЦИАЛИЗАЦИЯ СТАРЫХ ТАБЛИЦ
# =====================================================

def init_db():

    with get_connection() as db:

        db.execute("""
            CREATE TABLE IF NOT EXISTS sources (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                source_type TEXT NOT NULL,
                api_url TEXT NOT NULL,
                language TEXT NOT NULL,
                enabled INTEGER NOT NULL DEFAULT 1,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

        db.execute("""
            CREATE TABLE IF NOT EXISTS quotes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                external_id TEXT,
                text TEXT NOT NULL,
                original_text TEXT,
                author TEXT,
                language TEXT NOT NULL,
                source_id INTEGER,
                source_url TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (source_id) REFERENCES sources(id)
            )
        """)

        db.execute("""
            CREATE TABLE IF NOT EXISTS quote_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                quote_id INTEGER NOT NULL,
                shown_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (quote_id) REFERENCES quotes(id)
            )
        """)

        db.execute("""
            CREATE TABLE IF NOT EXISTS hourly_quotes (
                hour_key TEXT PRIMARY KEY,
                quote_id INTEGER NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (quote_id) REFERENCES quotes(id)
            )
        """)

    # Инициализируем Neon.
    init_pg_db()


# =====================================================
# NEON — ИНИЦИАЛИЗАЦИЯ ТАБЛИЦ
# =====================================================

def init_pg_db():

    with get_pg_connection() as db:

        db.execute("""
            CREATE TABLE IF NOT EXISTS sources (
                id BIGSERIAL PRIMARY KEY,
                name TEXT NOT NULL,
                source_type TEXT NOT NULL,
                api_url TEXT NOT NULL,
                language TEXT NOT NULL,
                enabled INTEGER NOT NULL DEFAULT 1,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

        db.execute("""
            CREATE TABLE IF NOT EXISTS advice (
                id BIGSERIAL PRIMARY KEY,
                external_id TEXT UNIQUE,
                text TEXT NOT NULL,
                normalized_text TEXT NOT NULL UNIQUE,
                reply TEXT NOT NULL DEFAULT 'Совет',
                source_url TEXT,
                batch_id BIGINT NOT NULL DEFAULT 1,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

        db.execute("""
            ALTER TABLE advice
            ADD COLUMN IF NOT EXISTS batch_id BIGINT NOT NULL DEFAULT 1
        """)

        db.execute("""
            CREATE TABLE IF NOT EXISTS advice_batches (
                id BIGSERIAL PRIMARY KEY,
                status TEXT NOT NULL DEFAULT 'collecting',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                delivered_at TIMESTAMP
            )
        """)

        db.execute("""
            CREATE INDEX IF NOT EXISTS
            idx_advice_batch_id
            ON advice(batch_id)
        """)

        db.execute("""
            CREATE INDEX IF NOT EXISTS
            idx_advice_created_at
            ON advice(created_at)
        """)

        db.execute("""
            INSERT INTO advice_batches (status)
            SELECT 'collecting'
            WHERE NOT EXISTS (
                SELECT 1 FROM advice_batches
            )
        """)

        db.execute("""
            UPDATE advice_batches
            SET status = 'ready'
            WHERE id = (
                SELECT MAX(id) FROM advice_batches
            )
            AND (
                SELECT COUNT(*)
                FROM advice
                WHERE batch_id = (
                    SELECT MAX(id) FROM advice_batches
                )
            ) >= 720
            AND status = 'collecting'
        """)

    # Переносим источники из старой SQLite,
    # только если таблица Neon ещё пустая.

    with get_pg_connection() as pg:

        source_count = pg.execute(
            "SELECT COUNT(*) AS total FROM sources"
        ).fetchone()["total"]

        if source_count == 0:

            with get_connection() as sqlite_db:

                old_sources = sqlite_db.execute(
                    "SELECT * FROM sources ORDER BY id"
                ).fetchall()

            for source in old_sources:

                with get_pg_connection() as pg_insert:

                    pg_insert.execute(
                        """
                        INSERT INTO sources (
                            id,
                            name,
                            source_type,
                            api_url,
                            language,
                            enabled,
                            created_at
                        )
                        VALUES (
                            %s, %s, %s, %s, %s, %s, %s
                        )
                        ON CONFLICT (id) DO NOTHING
                        """,
                        (
                            source["id"],
                            source["name"],
                            source["source_type"],
                            source["api_url"],
                            source["language"],
                            source["enabled"],
                            source["created_at"]
                        )
                    )

    # Синхронизируем последовательность ID.
    with get_pg_connection() as pg:

        pg.execute("""
            SELECT setval(
                pg_get_serial_sequence('sources', 'id'),
                COALESCE((SELECT MAX(id) FROM sources), 1),
                EXISTS(SELECT 1 FROM sources)
            )
        """)

        pg_sources = pg.execute(
            "SELECT * FROM sources ORDER BY id"
        ).fetchall()

    # SQLite сохраняет совместимые копии источников
    # для старых цитат и их связей.

    with get_connection() as sqlite_db:

        for source in pg_sources:

            sqlite_db.execute(
                """
                INSERT OR REPLACE INTO sources (
                    id,
                    name,
                    source_type,
                    api_url,
                    language,
                    enabled,
                    created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    source["id"],
                    source["name"],
                    source["source_type"],
                    source["api_url"],
                    source["language"],
                    source["enabled"],
                    source["created_at"]
                )
            )


# =====================================================
# ИСТОЧНИКИ — NEON
# =====================================================

def get_sources():

    with get_pg_connection() as db:

        rows = db.execute(
            "SELECT * FROM sources ORDER BY id DESC"
        ).fetchall()

    return rows


def get_source(source_id: int):

    with get_pg_connection() as db:

        return db.execute(
            "SELECT * FROM sources WHERE id = %s",
            (source_id,)
        ).fetchone()


def add_source(
    name: str,
    api_url: str,
    source_type: str,
    language: str
):

    with get_pg_connection() as db:

        source = db.execute(
            """
            INSERT INTO sources (
                name,
                api_url,
                source_type,
                language
            )
            VALUES (%s, %s, %s, %s)
            RETURNING *
            """,
            (
                name.strip(),
                api_url.strip(),
                source_type,
                language
            )
        ).fetchone()

    # Обновляем локальную копию для старых цитат.

    with get_connection() as sqlite_db:

        sqlite_db.execute(
            """
            INSERT OR REPLACE INTO sources (
                id, name, source_type, api_url,
                language, enabled, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                source["id"],
                source["name"],
                source["source_type"],
                source["api_url"],
                source["language"],
                source["enabled"],
                source["created_at"]
            )
        )

    return source["id"]


def toggle_source(source_id: int):

    with get_pg_connection() as db:

        source = db.execute(
            """
            UPDATE sources
            SET enabled = CASE
                WHEN enabled = 1 THEN 0
                ELSE 1
            END
            WHERE id = %s
            RETURNING *
            """,
            (source_id,)
        ).fetchone()

    if source is None:
        return False

    with get_connection() as sqlite_db:

        sqlite_db.execute(
            """
            UPDATE sources
            SET enabled = ?
            WHERE id = ?
            """,
            (source["enabled"], source_id)
        )

    return True


# =====================================================
# СТАРАЯ СИСТЕМА ЦИТАТ — SQLITE
# =====================================================

def save_quote(quote: dict, source_id: int):

    with get_connection() as db:

        existing = db.execute(
            """
            SELECT id FROM quotes
            WHERE external_id = ? AND source_id = ?
            """,
            (quote.get("external_id"), source_id)
        ).fetchone()

        if existing:

            db.execute(
                """
                UPDATE quotes
                SET text = ?,
                    original_text = ?,
                    author = ?,
                    language = ?,
                    source_url = ?
                WHERE id = ?
                """,
                (
                    quote["text"],
                    quote.get("original_text"),
                    quote.get("author"),
                    quote["language"],
                    quote.get("source_url"),
                    existing["id"]
                )
            )

            return existing["id"], False

        cursor = db.execute(
            """
            INSERT INTO quotes (
                external_id,
                text,
                original_text,
                author,
                language,
                source_id,
                source_url
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                quote.get("external_id"),
                quote["text"],
                quote.get("original_text"),
                quote.get("author"),
                quote["language"],
                source_id,
                quote.get("source_url")
            )
        )

        return cursor.lastrowid, True


def get_hourly_quote(hour_key: str):

    with get_connection() as db:

        return db.execute(
            """
            SELECT quotes.*
            FROM hourly_quotes
            JOIN quotes
                ON quotes.id = hourly_quotes.quote_id
            WHERE hourly_quotes.hour_key = ?
            """,
            (hour_key,)
        ).fetchone()


def save_hourly_quote(hour_key: str, quote_id: int):

    with get_connection() as db:

        db.execute(
            """
            INSERT OR IGNORE INTO hourly_quotes (
                hour_key,
                quote_id
            )
            VALUES (?, ?)
            """,
            (hour_key, quote_id)
        )

        result = db.execute(
            """
            SELECT quote_id
            FROM hourly_quotes
            WHERE hour_key = ?
            """,
            (hour_key,)
        ).fetchone()

        return result["quote_id"]


def get_quote_archive(limit: int = 720):

    with get_connection() as db:

        rows = db.execute(
            """
            SELECT
                id,
                external_id,
                text,
                original_text,
                author,
                language,
                source_id,
                source_url,
                created_at
            FROM quotes
            WHERE text IS NOT NULL
              AND TRIM(text) != ''
            ORDER BY id ASC
            LIMIT ?
            """,
            (limit,)
        ).fetchall()

    return [dict(row) for row in rows]


# =====================================================
# СОВЕТЫ RANDOMES — NEON
# =====================================================

def advice_exists(text: str) -> bool:
    """Проверяет точное совпадение после той же нормализации, что и UNIQUE."""
    normalized = normalize_advice_text(text)
    if not normalized:
        return False

    with get_pg_connection() as db:
        row = db.execute(
            "SELECT 1 FROM advice WHERE normalized_text = %s LIMIT 1",
            (normalized,)
        ).fetchone()

    return row is not None


def save_advice(advice: dict, batch_id: int = 1):

    text = advice.get("text", "")

    if not isinstance(text, str):
        raise ValueError("Текст совета должен быть строкой")

    text = text.strip()

    if not text:
        raise ValueError("Пустой текст совета")

    normalized = normalize_advice_text(text)

    if not normalized:
        raise ValueError("Некорректный текст совета")

    external_id = advice.get("external_id")

    with get_pg_connection() as db:

        result = db.execute(
            """
            INSERT INTO advice (
                external_id,
                text,
                normalized_text,
                reply,
                source_url,
                batch_id
            )
            VALUES (%s, %s, %s, %s, %s, %s)
            ON CONFLICT DO NOTHING
            RETURNING id
            """,
            (
                external_id,
                text,
                normalized,
                advice.get("reply") or "Совет",
                advice.get("source_url"),
                batch_id
            )
        ).fetchone()

        if result:
            return result["id"], True

        existing = None

        if external_id is not None:

            existing = db.execute(
                """
                SELECT id FROM advice
                WHERE external_id = %s
                """,
                (external_id,)
            ).fetchone()

        if existing is None:

            existing = db.execute(
                """
                SELECT id FROM advice
                WHERE normalized_text = %s
                """,
                (normalized,)
            ).fetchone()

        if existing:
            return existing["id"], False

        raise RuntimeError(
            "Не удалось сохранить совет в Neon"
        )


def get_current_advice_batch():

    with get_pg_connection() as db:
        batch = db.execute(
            """
            SELECT id, status
            FROM advice_batches
            WHERE status IN ('collecting', 'ready')
            ORDER BY id DESC
            LIMIT 1
            """
        ).fetchone()

        if batch is None:
            batch = db.execute(
                """
                INSERT INTO advice_batches (status)
                VALUES ('collecting')
                RETURNING id, status
                """
            ).fetchone()

    return batch


def get_advice_batch_count(batch_id: int):

    with get_pg_connection() as db:
        result = db.execute(
            """
            SELECT COUNT(*) AS total
            FROM advice
            WHERE batch_id = %s
            """,
            (batch_id,)
        ).fetchone()

    return result["total"]


def complete_advice_batch_if_ready(batch_id: int, target: int = 720):

    with get_pg_connection() as db:
        result = db.execute(
            """
            UPDATE advice_batches
            SET status = 'ready'
            WHERE id = %s
              AND status = 'collecting'
              AND (
                  SELECT COUNT(*)
                  FROM advice
                  WHERE batch_id = %s
              ) >= %s
            RETURNING id
            """,
            (batch_id, batch_id, target)
        ).fetchone()

    return result is not None


def confirm_advice_batch(batch_id: int, target: int = 720):

    with get_pg_connection() as db:
        batch = db.execute(
            """
            SELECT id, status
            FROM advice_batches
            WHERE id = %s
            FOR UPDATE
            """,
            (batch_id,)
        ).fetchone()

        if batch is None:
            raise ValueError("Партия советов не найдена")

        if batch["status"] == "delivered":
            current = db.execute(
                """
                SELECT id
                FROM advice_batches
                WHERE status IN ('collecting', 'ready')
                ORDER BY id DESC
                LIMIT 1
                """
            ).fetchone()

            return current["id"] if current else None, False

        count = db.execute(
            """
            SELECT COUNT(*) AS total
            FROM advice
            WHERE batch_id = %s
            """,
            (batch_id,)
        ).fetchone()["total"]

        if count < target or batch["status"] != "ready":
            raise ValueError(
                f"Партия ещё не готова: {count}/{target}"
            )

        db.execute(
            """
            UPDATE advice_batches
            SET status = 'delivered',
                delivered_at = CURRENT_TIMESTAMP
            WHERE id = %s
            """,
            (batch_id,)
        )

        next_batch = db.execute(
            """
            INSERT INTO advice_batches (status)
            VALUES ('collecting')
            RETURNING id
            """
        ).fetchone()

    return next_batch["id"], True


def get_advice_archive(limit: int = 720, batch_id: int = None):

    if batch_id is None:
        batch = get_current_advice_batch()
        batch_id = batch["id"]

    with get_pg_connection() as db:
        rows = db.execute(
            """
            SELECT
                id,
                text,
                reply,
                source_url,
                created_at
            FROM advice
            WHERE batch_id = %s
              AND text IS NOT NULL
              AND TRIM(text) != ''
            ORDER BY id ASC
            LIMIT %s
            """,
            (batch_id, limit)
        ).fetchall()

    return rows


def get_advice_count(batch_id: int = None):

    if batch_id is None:
        batch = get_current_advice_batch()
        batch_id = batch["id"]

    return get_advice_batch_count(batch_id)


def get_total_advice_count():

    with get_pg_connection() as db:
        result = db.execute(
            "SELECT COUNT(*) AS total FROM advice"
        ).fetchone()

    return result["total"]


# =====================================================
# ЗАПУСК
# =====================================================

if __name__ == "__main__":

    init_db()

    print("Database initialized successfully!")
    print(f"SQLite database: {DB_PATH}")
    print(f"Neon advice count: {get_advice_count()}")
