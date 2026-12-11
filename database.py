
import sqlite3
import unicodedata
from pathlib import Path


DB_PATH = Path(__file__).parent / "data" / "dailywisdom.db"


# =====================================================
# ПОДКЛЮЧЕНИЕ К БАЗЕ
# =====================================================

def get_connection():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)

    connection = sqlite3.connect(DB_PATH)
    connection.row_factory = sqlite3.Row

    return connection


# =====================================================
# НОРМАЛИЗАЦИЯ СОВЕТОВ
# =====================================================

def normalize_advice_text(text: str) -> str:
    """
    Убирает различия в регистре, пробелах и пунктуации.
    Используется для поиска повторяющихся советов.
    """

    text = unicodedata.normalize("NFC", text)
    text = text.casefold()

    return "".join(
        char for char in text
        if char.isalnum()
    )


# =====================================================
# ИНИЦИАЛИЗАЦИЯ БАЗЫ
# =====================================================

def init_db():

    with get_connection() as db:

        # -------------------------
        # ИСТОЧНИКИ ЦИТАТ
        # -------------------------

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

        # -------------------------
        # ЦИТАТЫ
        # -------------------------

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

        # -------------------------
        # ИСТОРИЯ ЦИТАТ
        # -------------------------

        db.execute("""
            CREATE TABLE IF NOT EXISTS quote_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                quote_id INTEGER NOT NULL,
                shown_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (quote_id) REFERENCES quotes(id)
            )
        """)

        # -------------------------
        # ЕЖЕЧАСОВЫЕ ЦИТАТЫ
        # -------------------------

        db.execute("""
            CREATE TABLE IF NOT EXISTS hourly_quotes (
                hour_key TEXT PRIMARY KEY,
                quote_id INTEGER NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (quote_id) REFERENCES quotes(id)
            )
        """)

        # -------------------------
        # СОВЕТЫ
        # -------------------------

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
        # МИГРАЦИЯ СТАРОЙ БАЗЫ
        # -------------------------

        columns = {
            row["name"]
            for row in db.execute(
                "PRAGMA table_info(advice)"
            ).fetchall()
        }

        if "normalized_text" not in columns:
            db.execute("""
                ALTER TABLE advice
                ADD COLUMN normalized_text TEXT
            """)

        # Заполняем нормализованные тексты
        # для ранее сохранённых советов.

        rows = db.execute("""
            SELECT id, text
            FROM advice
            WHERE normalized_text IS NULL
        """).fetchall()

        for row in rows:
            db.execute("""
                UPDATE advice
                SET normalized_text = ?
                WHERE id = ?
            """, (
                normalize_advice_text(row["text"]),
                row["id"]
            ))

        # Индекс ускоряет поиск повторов.
        db.execute("""
            CREATE INDEX IF NOT EXISTS
            idx_advice_normalized_text
            ON advice(normalized_text)
        """)


# =====================================================
# СТАРАЯ СИСТЕМА ЦИТАТ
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
# НОВАЯ СИСТЕМА СОВЕТОВ RANDOMES
# =====================================================

def save_advice(advice: dict):
    """
    Сохраняет совет, если его ещё нет в базе.

    Возвращает:
        (id, True)  — новый совет сохранён.
        (id, False) — такой совет уже существует.
    """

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

    with get_connection() as db:

        # Проверяем внешний ID.
        if external_id is not None:

            existing = db.execute(
                """
                SELECT id
                FROM advice
                WHERE external_id = ?
                """,
                (external_id,)
            ).fetchone()

            if existing:
                return existing["id"], False

        # Проверяем совпадение текста.
        existing = db.execute(
            """
            SELECT id
            FROM advice
            WHERE normalized_text = ?
            LIMIT 1
            """,
            (normalized,)
        ).fetchone()

        if existing:
            return existing["id"], False

        # Добавляем новый совет.
        try:
            cursor = db.execute(
                """
                INSERT INTO advice (
                    external_id,
                    text,
                    normalized_text,
                    reply,
                    source_url
                )
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    external_id,
                    text,
                    normalized,
                    advice.get("reply") or "Совет",
                    advice.get("source_url")
                )
            )

            return cursor.lastrowid, True

        except sqlite3.IntegrityError:

            # Например, если внешний ID уже успел
            # сохраниться параллельным запросом.
            if external_id is not None:

                existing = db.execute(
                    """
                    SELECT id
                    FROM advice
                    WHERE external_id = ?
                    """,
                    (external_id,)
                ).fetchone()

                if existing:
                    return existing["id"], False

            raise


def get_advice_archive(limit: int = 720):
    """
    Возвращает архив уникальных советов.
    """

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


def get_advice_count():
    """
    Возвращает количество сохранённых советов.
    """

    with get_connection() as db:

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
    print(f"Database: {DB_PATH}")
    print(f"Advice count: {get_advice_count()}")
