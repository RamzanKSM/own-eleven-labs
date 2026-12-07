"""SQLite access: one short-lived connection per unit of work, WAL mode."""

from __future__ import annotations

import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

SCHEMA_VERSION = 1


def now() -> int:
    return int(time.time())


def connect(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path, timeout=15, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("pragma foreign_keys = on")
    conn.execute("pragma busy_timeout = 15000")
    return conn


def init_db(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = connect(path)
    try:
        conn.execute("pragma journal_mode = wal")
        conn.execute("pragma synchronous = normal")
        schema = (Path(__file__).with_name("schema.sql")).read_text(encoding="utf-8")
        conn.executescript(schema)
        row = conn.execute("select value from meta where key='schema_version'").fetchone()
        if row is None:
            conn.execute("insert into meta(key, value) values('schema_version', ?)", (str(SCHEMA_VERSION),))
    finally:
        conn.close()


class Database:
    def __init__(self, path: Path):
        self.path = path

    @contextmanager
    def conn(self) -> Iterator[sqlite3.Connection]:
        conn = connect(self.path)
        try:
            yield conn
        finally:
            conn.close()

    @contextmanager
    def tx(self, immediate: bool = True) -> Iterator[sqlite3.Connection]:
        """A write transaction. BEGIN IMMEDIATE takes the write lock up front, so leasing never races."""
        conn = connect(self.path)
        try:
            conn.execute("begin immediate" if immediate else "begin")
            try:
                yield conn
            except BaseException:
                conn.execute("rollback")
                raise
            else:
                conn.execute("commit")
        finally:
            conn.close()

    def one(self, sql: str, args: tuple = ()) -> sqlite3.Row | None:
        with self.conn() as c:
            return c.execute(sql, args).fetchone()

    def all(self, sql: str, args: tuple = ()) -> list[sqlite3.Row]:
        with self.conn() as c:
            return c.execute(sql, args).fetchall()

    def run(self, sql: str, args: tuple = ()) -> int:
        with self.tx() as c:
            cur = c.execute(sql, args)
            return cur.lastrowid if cur.lastrowid else cur.rowcount

    def backup(self, target: Path) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        src = connect(self.path)
        dst = sqlite3.connect(target)
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()


def row_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    return dict(row) if row is not None else None
