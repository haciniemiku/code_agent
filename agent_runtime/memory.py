from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .models import utc_now


@dataclass(frozen=True)
class MemoryRecord:
    key: str
    kind: str
    value: dict[str, Any]
    run_id: str | None
    updated_at: str


class MemoryStore:
    """Small structured memory store backed by sqlite."""

    def __init__(self, db_path: Path):
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.db_path)

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                create table if not exists memories (
                    key text primary key,
                    kind text not null,
                    value text not null,
                    run_id text,
                    updated_at text not null
                )
                """
            )
            conn.execute("create index if not exists idx_memories_kind on memories(kind)")

    def put(self, key: str, kind: str, value: dict[str, Any], run_id: str | None = None) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                insert into memories(key, kind, value, run_id, updated_at)
                values (?, ?, ?, ?, ?)
                on conflict(key) do update set
                    kind=excluded.kind,
                    value=excluded.value,
                    run_id=excluded.run_id,
                    updated_at=excluded.updated_at
                """,
                (key, kind, json.dumps(value, ensure_ascii=False), run_id, utc_now()),
            )

    def get(self, key: str) -> MemoryRecord | None:
        with self._connect() as conn:
            row = conn.execute(
                "select key, kind, value, run_id, updated_at from memories where key = ?",
                (key,),
            ).fetchone()
        if row is None:
            return None
        return MemoryRecord(
            key=row[0],
            kind=row[1],
            value=json.loads(row[2]),
            run_id=row[3],
            updated_at=row[4],
        )

    def search(self, kind: str | None = None, limit: int = 20) -> list[MemoryRecord]:
        sql = "select key, kind, value, run_id, updated_at from memories"
        args: tuple[Any, ...] = ()
        if kind:
            sql += " where kind = ?"
            args = (kind,)
        sql += " order by updated_at desc limit ?"
        args = (*args, limit)
        with self._connect() as conn:
            rows = conn.execute(sql, args).fetchall()
        return [
            MemoryRecord(
                key=row[0],
                kind=row[1],
                value=json.loads(row[2]),
                run_id=row[3],
                updated_at=row[4],
            )
            for row in rows
        ]
