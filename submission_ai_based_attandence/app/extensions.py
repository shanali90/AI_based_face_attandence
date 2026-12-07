"""Flask extension instances and SQLite pragma initialization."""

from __future__ import annotations

import sqlite3
from typing import Any

from flask_sqlalchemy import SQLAlchemy
from flask_wtf.csrf import CSRFProtect
from sqlalchemy import event
from sqlalchemy.engine import Engine

db = SQLAlchemy()
csrf = CSRFProtect()

_sqlite_pragma_registered = False


def _enable_sqlite_foreign_keys(dbapi_connection: Any, connection_record: Any) -> None:
    if isinstance(dbapi_connection, sqlite3.Connection):
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA busy_timeout=10000")
            db_row = cursor.execute("PRAGMA database_list").fetchone()
            # Enable WAL only for file-backed SQLite databases (never ':memory:').
            if db_row and len(db_row) >= 3 and db_row[2]:
                cursor.execute("PRAGMA journal_mode=WAL")
                cursor.execute("PRAGMA synchronous=NORMAL")
        finally:
            cursor.close()


def init_extensions(app) -> None:
    """Bind Flask extensions and SQLite safety hooks to the application."""
    global _sqlite_pragma_registered
    if not _sqlite_pragma_registered:
        event.listen(Engine, "connect", _enable_sqlite_foreign_keys)
        _sqlite_pragma_registered = True

    db.init_app(app)
    csrf.init_app(app)
