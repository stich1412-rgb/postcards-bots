"""PostgreSQL backend compatible with the bot's small SQLite cursor interface."""

from __future__ import annotations

import asyncio
import re
import subprocess
from pathlib import Path
from typing import Any

import psycopg
from psycopg.conninfo import conninfo_to_dict


class CompatibleRow(dict):
    """Support both row['column'] and the SQLite row[0] convention."""

    def __getitem__(self, key: str | int) -> Any:
        if isinstance(key, int):
            return list(self.values())[key]
        return super().__getitem__(key)


def compatible_row(cursor):
    columns = [column.name for column in (cursor.description or ())]

    def make_row(values):
        return CompatibleRow(zip(columns, values))

    return make_row


def postgres_sql(sql: str) -> str:
    """Translate the three SQLite conveniences used by shared queries."""
    sql = sql.strip()
    sql = re.sub(r"^BEGIN IMMEDIATE\b", "BEGIN", sql, flags=re.IGNORECASE)
    ignore = bool(re.match(r"^INSERT OR IGNORE\b", sql, re.IGNORECASE))
    if ignore:
        sql = re.sub(r"^INSERT OR IGNORE\b", "INSERT", sql, flags=re.IGNORECASE)
        sql += " ON CONFLICT DO NOTHING"
    if "?" in sql:
        sql = sql.replace("?", "%s")
    return sql


class PgCompatConnection:
    def __init__(self, connection: psycopg.AsyncConnection):
        self.connection = connection

    async def execute(self, sql: str, parameters=()):
        return await self.connection.execute(postgres_sql(sql), parameters)

    async def executemany(self, sql: str, parameters):
        async with self.connection.cursor() as cursor:
            await cursor.executemany(postgres_sql(sql), parameters)
            return cursor

    async def commit(self) -> None:
        await self.connection.commit()

    async def rollback(self) -> None:
        await self.connection.rollback()

    async def close(self) -> None:
        await self.connection.close()


def postgres_schema(sqlite_schema: str) -> list[str]:
    """The shared CREATE statements use portable types apart from INTEGER width."""
    statements = []
    for part in sqlite_schema.split(";"):
        statement = part.strip()
        if not statement or statement.upper().startswith("PRAGMA "):
            continue
        statement = re.sub(r"\bINTEGER\b", "BIGINT", statement)
        statement = re.sub(
            r"\bREFERENCES\s+([a-z_]+)\s*\(([a-z_]+)\)",
            r"REFERENCES \1(\2) DEFERRABLE INITIALLY DEFERRED",
            statement, flags=re.IGNORECASE,
        )
        statements.append(statement)
    return statements


async def postgres_dump(dsn: str, destination: Path) -> None:
    """Write a consistent custom-format dump without exposing the password in argv."""
    connection = conninfo_to_dict(dsn)
    environment = __import__("os").environ.copy()
    environment["PGPASSWORD"] = connection.get("password", "")
    command = [
        "pg_dump", "--format=custom", "--no-owner", "--no-acl", "--file", str(destination),
        "--host", connection.get("host", "db"),
        "--port", str(connection.get("port", "5432")),
        "--username", connection.get("user", "maxbot"),
        "--dbname", connection.get("dbname", "maxbot"),
    ]

    def dump() -> None:
        subprocess.run(command, env=environment, check=True, timeout=180,
                       capture_output=True)

    await asyncio.to_thread(dump)
