import sqlite3
from contextlib import contextmanager
from pathlib import Path


class Database:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
              CREATE TABLE IF NOT EXISTS documents (
                id INTEGER PRIMARY KEY, name TEXT UNIQUE NOT NULL, revision TEXT NOT NULL DEFAULT '',
                active_hash TEXT NOT NULL DEFAULT '', ticket TEXT NOT NULL, status TEXT NOT NULL,
                error TEXT NOT NULL DEFAULT '', updated TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
              CREATE TABLE IF NOT EXISTS chunks (
                id TEXT PRIMARY KEY, document INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
                ordinal INTEGER NOT NULL, section TEXT NOT NULL, body TEXT NOT NULL, tokens TEXT NOT NULL);
              CREATE INDEX IF NOT EXISTS chunks_doc ON chunks(document,ordinal);
              CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
              CREATE TABLE IF NOT EXISTS turns (
                id TEXT PRIMARY KEY, user TEXT NOT NULL, room TEXT NOT NULL, question TEXT NOT NULL,
                answer TEXT NOT NULL DEFAULT '', outcome TEXT NOT NULL DEFAULT 'running',
                model TEXT NOT NULL, trace TEXT NOT NULL DEFAULT '[]', tokens INTEGER,
                error TEXT NOT NULL DEFAULT '', created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
              CREATE INDEX IF NOT EXISTS turns_session ON turns(user,room,created);
            """)
            db.execute(
                "UPDATE documents SET status='failed', error='索引被中断，可重新上传' WHERE status='pending'"
            )
            db.execute("UPDATE turns SET outcome='error',error='服务重启中断' WHERE outcome='running'")

    @contextmanager
    def connect(self):
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def rows(self, sql: str, args: tuple = ()) -> list[dict]:
        with self.connect() as db:
            return [dict(row) for row in db.execute(sql, args)]

    def setting(self, key: str, default: str) -> str:
        rows = self.rows("SELECT value FROM settings WHERE key=?", (key,))
        return rows[0]["value"] if rows else default

    def set(self, key: str, value: str):
        with self.connect() as db:
            db.execute("INSERT OR REPLACE INTO settings VALUES (?,?)", (key, value))
