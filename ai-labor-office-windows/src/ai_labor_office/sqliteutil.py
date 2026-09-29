"""살아 있는 SQLite를 읽기 전에 복사한다.

원본을 직접 열면 CLI가 쓰는 WAL과 경합한다. db, -wal, -shm을 임시 폴더로 복사한 뒤
그 복사본만 연다. 실패하면 SQLiteError로 감싼다. 임시 폴더는 항상 지운다.
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import TypeVar

T = TypeVar("T")


class SQLiteError(Exception):
    pass


def with_sqlite_copy(src: str | Path, label: str, body: Callable[[sqlite3.Connection], T]) -> T:
    source = Path(src)
    tmp = Path(tempfile.mkdtemp(prefix=f"aiusage-{label}-{os.getpid()}-"))
    try:
        name = source.name
        for suffix in ("", "-wal", "-shm"):
            extra = Path(str(source) + suffix)
            if extra.is_file():
                shutil.copy2(extra, tmp / (name + suffix))
        db_path = tmp / name
        conn = sqlite3.connect(f"file:{db_path}?mode=rw", uri=True)
        try:
            conn.row_factory = sqlite3.Row
            return body(conn)
        finally:
            conn.close()
    except sqlite3.Error as exc:
        raise SQLiteError(str(exc)) from exc
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
