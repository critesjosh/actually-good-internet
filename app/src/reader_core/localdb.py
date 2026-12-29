"""sqlite3 stand-in for D1, for tests and local runs. Not used inside Workers."""

from __future__ import annotations

import sqlite3
from pathlib import Path

MIGRATIONS = Path(__file__).resolve().parents[2] / "migrations"


class SqliteDatabase:
    def __init__(self, path: str = ":memory:"):
        self.conn = sqlite3.connect(path)
        self.conn.row_factory = sqlite3.Row
        done = self.conn.execute("PRAGMA user_version").fetchone()[0]
        files = sorted(MIGRATIONS.glob("*.sql"))
        for n, f in enumerate(files[done:], start=done + 1):
            self.conn.executescript(f.read_text())
            self.conn.execute(f"PRAGMA user_version = {n}")

    async def all(self, sql: str, *params) -> list[dict]:
        with self.conn:  # an UPDATE with RETURNING is saved too
            return [dict(r) for r in self.conn.execute(sql, params)]

    async def run(self, sql: str, *params) -> None:
        with self.conn:
            self.conn.execute(sql, params)

    async def batch(self, statements: list[tuple]) -> None:
        with self.conn:
            for sql, *params in statements:
                self.conn.execute(sql, params)
