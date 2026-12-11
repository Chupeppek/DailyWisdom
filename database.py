
import sqlite3
from pathlib import Path

DB_PATH = Path(__file__).parent / "data" / "dailywisdom.db"


def get_connection():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)

    connection = sqlite3.connect(DB_PATH)
    connection.row_factory = sqlite3.Row
    return connection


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

        # Новая база советов
        db.execute("""
            CREATE TABLE IF NOT EXISTS advice (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                external_id TEXT UNIQUE,
                text TEXT NOT NULL,
                reply TEXT NOT NULL DEFAULT 'Совет',
                source_url TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)


# -------------------------
# СТАРАЯ СИСТЕМА ЦИТАТ
# -------------------------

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
            JOIN quotes ON quotes.id = hourly_quotes.quote_id
            WHERE hourly_quotes.hour_key = ?
            """,
            (hour_key,)
        ).fetchone()


def save_hourly_quote(hour_key: str, quote_id: int):
    with get_connection() as db:
        db.execute(
            """
            INSERT OR IGNORE INTO hourly_quotes (hour_key, quote_id)
            VALUES (?, ?)
            """,
            (hour_key, quote_id)
        )

        return db.execute(
            """
            SELECT quote_id
            FROM hourly_quotes
            WHERE hour_key = ?
            """,
            (hour_key,)
        ).fetchone()["quote_id"]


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


# -------------------------
# НОВАЯ СИСТЕМА СОВЕТОВ
# -------------------------

def save_advice(advice: dict):
    with get_connection() as db:
        external_id = advice.get("external_id")

        if external_id is not None:
            existing = db.execute(
                "SELECT id FROM advice WHERE external_id = ?",
                (external_id,)
            ).fetchone()

            if existing:
                db.execute(
                    """
                    UPDATE advice
                    SET text = ?,
                        reply = ?,
                        source_url = ?
                    WHERE id = ?
                    """,
                    (
                        advice["text"],
                        advice.get("reply") or "Совет",
                        advice.get("source_url"),
                        existing["id"]
                    )
                )
                return existing["id"], False

        cursor = db.execute(
            """
            INSERT INTO advice (
                external_id,
                text,
                reply,
                source_url
            )
            VALUES (?, ?, ?, ?)
            """,
            (
                external_id,
                advice["text"],
                advice.get("reply") or "Совет",
                advice.get("source_url")
            )
        )

        return cursor.lastrowid, True


def get_advice_archive(limit: int = 10000):
    with get_connection() as db:
        rows = db.execute(
            """
            SELECT
                id,
                text,
                reply,
                source_url,
                created_at
            FROM advice
            WHERE text IS NOT NULL
              AND TRIM(text) != ''
            ORDER BY id ASC
            LIMIT ?
            """,
            (limit,)
        ).fetchall()

    return [dict(row) for row in rows]


if __name__ == "__main__":
    init_db()
    print(f"Database initialized: {DB_PATH}")
