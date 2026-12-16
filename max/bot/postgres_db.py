"""PostgreSQL backend compatible with the bot's small SQLite cursor interface."""

from __future__ import annotations

import asyncio
import os
import re
import subprocess
from pathlib import Path
from typing import Any

import psycopg
from psycopg.conninfo import conninfo_to_dict


SKIP_IDLE_COMMIT = os.getenv('DB_SKIP_IDLE_COMMIT', '1').strip() != '0'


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
    def __init__(self, connection: psycopg.AsyncConnection, *, reconnect_factory=None):
        self.connection = connection
        self._reconnect_factory = reconnect_factory
        self._reconnect_lock = asyncio.Lock()
        self._transaction_connection = None
        self._closing = False

    @staticmethod
    def _disconnected(connection, exc=None) -> bool:
        state = str(getattr(exc, 'sqlstate', '') or '')
        return (bool(getattr(connection, 'closed', False))
                or bool(getattr(connection, 'broken', False))
                or state.startswith('08') or state in {'57P01', '57P02', '57P03'})

    async def _repair(self, failed_connection) -> None:
        if self._reconnect_factory is None or self._closing:
            return
        async with self._reconnect_lock:
            if self.connection is not failed_connection:
                return
            replacement = await self._reconnect_factory()
            self.connection = replacement
            # Never replay SQL here. The failed operation may have committed.
            try:
                await failed_connection.close()
            except Exception:
                pass

    async def _perform(self, operation):
        connection = self.connection
        if self._disconnected(connection):
            await self._repair(connection)
            connection = self.connection
        if (self._transaction_connection is not None
                and self._transaction_connection is not connection):
            raise psycopg.OperationalError('Connection lost during transaction; rollback required')
        try:
            return await operation(connection)
        except (psycopg.OperationalError, psycopg.InterfaceError) as exc:
            if self._disconnected(connection, exc):
                try:
                    await self._repair(connection)
                except Exception:
                    # Preserve the original failure; a later operation may reconnect.
                    pass
            raise

    async def execute(self, sql: str, parameters=()):
        translated = postgres_sql(sql)
        async def perform(current):
            result = await current.execute(translated, parameters)
            if translated.upper().startswith('BEGIN'):
                self._transaction_connection = current
            return result
        return await self._perform(perform)

    async def executemany(self, sql: str, parameters):
        async def perform(connection):
            async with connection.cursor() as cursor:
                await cursor.executemany(postgres_sql(sql), parameters)
                return cursor
        return await self._perform(perform)

    async def commit(self) -> None:
        if self._disconnected(self.connection):
            await self._repair(self.connection)
            raise psycopg.OperationalError('Connection lost before commit confirmation')
        if SKIP_IDLE_COMMIT and self._transaction_connection is None:
            # The connection is in autocommit mode: a statement outside BEGIN is
            # already committed when execute() returns, and COMMIT would be one
            # more round trip that does nothing. libpq knows the state locally.
            try:
                idle = (self.connection.info.transaction_status
                        == psycopg.pq.TransactionStatus.IDLE)
            except Exception:
                idle = False
            if idle:
                return
        await self._perform(lambda current: current.commit())
        self._transaction_connection = None

    async def rollback(self) -> None:
        # A replacement connection has no old transaction to roll back.
        self._transaction_connection = None
        connection = self.connection
        if self._disconnected(connection):
            await self._repair(connection)
            return
        await self._perform(lambda current: current.rollback())

    async def close(self) -> None:
        self._closing = True
        self._transaction_connection = None
        await self.connection.close()


def postgres_schema(sqlite_schema: str) -> list[str]:
    """The shared CREATE statements use portable types apart from INTEGER width."""
    archived_visit_reports = {'campaign_visit_report', 'channel_post_visit_report', 'partner_visit_report'}
    statements = []
    for part in sqlite_schema.split(";"):
        statement = part.strip()
        if not statement or statement.upper().startswith("PRAGMA "):
            continue
        if statement.startswith("CREATE VIEW IF NOT EXISTS "):
            view_name = statement.split()[5]
            if view_name in archived_visit_reports:
                # Production archives extend these views. Leave their definition
                # intact on startup, while still creating them in new databases.
                create = statement.replace("CREATE VIEW IF NOT EXISTS ", "CREATE VIEW ", 1)
                statement = (f"DO $visit_view$ BEGIN IF to_regclass('{view_name}') IS NULL THEN\n"
                             f"{create};\nEND IF; END $visit_view$")
            else:
                statement = statement.replace("CREATE VIEW IF NOT EXISTS ", "CREATE OR REPLACE VIEW ", 1)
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
