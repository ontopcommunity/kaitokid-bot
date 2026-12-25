"""PostgreSQL (asyncpg) database layer for KaitoKid — replaces MongoDB/Motor.

Single shared asyncpg pool, created lazily on first use (asyncpg needs a
running event loop, so the pool cannot be built at import time). The DSN
comes from DATABASE_URL (config.env / environment), falling back to the
legacy DATABASE_URI variable. It points at the Supabase Postgres for this
bot via the aws-1 pooler (aws-1-ap-southeast-1.pooler.supabase.com:5432,
session mode; the aws-0 pooler has no tenant for this project, and the
direct host is IPv6-only which Render free cannot reach).

Schema: on first pool creation, if the kk_* tables are missing, the DDL
in sql/kaitokid_schema.sql is executed automatically (idempotent), so a
fresh database bootstraps itself on first startup.

Compatibility: `dbname` is kept as a small dict-like shim so code doing
dbname["autoapprove"] keeps working (only autoapprove.py uses it). It
returns a PgCollection exposing the Motor subset that plugin needs
(count_documents / insert_one / delete_one). This is not a full Motor
emulation; the database/* modules use the pool helpers below directly.
"""
import asyncio
import json
import os

import asyncpg

_pool: asyncpg.Pool | None = None
_pool_lock = None
_schema_ensured: bool = False


async def _ensure_schema(pool: asyncpg.Pool) -> None:
    """Create the kk_* tables on a fresh database (idempotent).

    Reads sql/kaitokid_schema.sql (repo root) and executes it only when
    the tables are missing, so a fresh Render Postgres bootstraps itself
    on the bot's first startup. Runs once per process.
    """
    global _schema_ensured
    if _schema_ensured:
        return
    _schema_ensured = True
    async with pool.acquire() as conn:
        n = await conn.fetchval(
            "SELECT count(*) FROM information_schema.tables "
            "WHERE table_schema='public' AND table_name LIKE 'kk_%'"
        )
        if n and n >= 20:
            return
        import pathlib

        sql_path = pathlib.Path(__file__).resolve().parent.parent / "sql" / "kaitokid_schema.sql"
        ddl = sql_path.read_text(encoding="utf-8")
        await conn.execute(ddl)


async def _init_conn(conn: asyncpg.Connection) -> None:
    """Register dict/list <-> JSONB codecs on a new pool connection.

    asyncpg returns jsonb as plain text by default, so without this a
    dict parameter is rejected and a fetched JSONB value comes back as a
    string. With these codecs, dict/list values round-trip naturally.
    """
    await conn.set_type_codec(
        "jsonb",
        encoder=lambda v: json.dumps(v, ensure_ascii=False),
        decoder=lambda v: json.loads(v),
        schema="pg_catalog",
        format="text",
    )
    await conn.set_type_codec(
        "json",
        encoder=lambda v: json.dumps(v, ensure_ascii=False),
        decoder=lambda v: json.loads(v),
        schema="pg_catalog",
        format="text",
    )


def _dsn() -> str:
    dsn = os.environ.get("DATABASE_URL") or os.environ.get("DATABASE_URI", "")
    if not dsn:
        raise RuntimeError(
            "DATABASE_URL (or DATABASE_URI) is not set; cannot open the database pool"
        )
    return dsn


async def get_pool() -> asyncpg.Pool:
    """Return the shared asyncpg pool, creating it on first use."""
    global _pool, _pool_lock
    if _pool is not None and not _pool.is_closing():
        return _pool
    if _pool_lock is None:
        _pool_lock = asyncio.Lock()
    async with _pool_lock:
        if _pool is not None and not _pool.is_closing():
            return _pool
        _pool = await asyncpg.create_pool(
            _dsn(),
            min_size=1,
            # Pool Supabase (session mode) chỉ cho tối đa 15 kết nối.
            # Để 5 để lúc deploy (2 process chồng nhau) không vượt 15.
            max_size=5,
            # Đóng kết nối nhàn rỗi sau 5 phút để trả slot cho pooler.
            max_inactive_connection_lifetime=300,
            timeout=30,
            init=_init_conn,
            command_timeout=30,
            max_queries=50000,
        )
        await _ensure_schema(_pool)
    return _pool


async def close_pool() -> None:
    """Close the shared pool (called on shutdown, if needed)."""
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None


async def fetchrow(query, *args):
    pool = await get_pool()
    async with pool.acquire() as conn:
        return await conn.fetchrow(query, *args)


async def fetch(query, *args):
    pool = await get_pool()
    async with pool.acquire() as conn:
        return await conn.fetch(query, *args)


async def fetchval(query, *args):
    pool = await get_pool()
    async with pool.acquire() as conn:
        return await conn.fetchval(query, *args)


async def execute(query, *args):
    pool = await get_pool()
    async with pool.acquire() as conn:
        return await conn.execute(query, *args)


class AsyncIterList(list):
    """A list that also supports `async for` (Motor cursors did).

    get_all_* helpers return this so plugins doing
    `async for row in await db.get_all_users():` keep working.
    """

    async def __aiter__(self):
        for item in self:
            yield item


class PgCollection:
    """Minimal Motor-collection-compatible wrapper over one table.

    Only the methods autoapprove.py uses are implemented. All operations
    are parameterised ($1, $2, ...) so no user input reaches the SQL.
    """

    def __init__(self, table: str):
        self._table = table

    async def count_documents(self, filter: dict) -> int:
        if "chat_id" in filter:
            return await fetchval(
                f"SELECT COUNT(*) FROM {self._table} WHERE chat_id = $1",
                filter["chat_id"],
            )
        return await fetchval(f"SELECT COUNT(*) FROM {self._table}")

    async def insert_one(self, doc: dict):
        cols = ", ".join(doc.keys())
        placeholders = ", ".join(f"${i + 1}" for i in range(len(doc)))
        await execute(
            f"INSERT INTO {self._table} ({cols}) VALUES ({placeholders}) "
            "ON CONFLICT DO NOTHING",
            *doc.values(),
        )

    async def delete_one(self, filter: dict):
        if "chat_id" in filter:
            await execute(
                f"DELETE FROM {self._table} WHERE chat_id = $1", filter["chat_id"]
            )


class _DbName:
    """dict-like shim: dbname["autoapprove"] -> PgCollection."""

    _TABLES = {"autoapprove": "kk_autoapprove"}

    def __getitem__(self, name: str) -> PgCollection:
        return PgCollection(self._TABLES[name])


dbname = _DbName()
