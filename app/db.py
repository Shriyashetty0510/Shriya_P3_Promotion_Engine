"""A thin database layer: PostgreSQL in Docker, SQLite for local tests.

Both backends run the same SQL (written with ? placeholders).

transaction(write, lock): a real transaction. A write transaction can take a lock key;
writes for the same key are serialised, other keys run in parallel:
  * PostgreSQL: pg_advisory_xact_lock(hash(key)), held until commit or rollback, so
    two replicas redeeming for the same customer queue on it. A hash collision only
    serialises two unrelated customers; it can never let two claims through.
  * SQLite: BEGIN IMMEDIATE, one database-wide write lock (correct, just coarser).

query() / append(): one statement, no transaction, one round trip. This is the quote
path, which needs no atomicity across statements. On PostgreSQL these use a separate
autocommit pool (synchronous_commit=on by default, so a quote is on disk before it is
returned; QUOTE_SYNC_COMMIT=off lets an append return before the WAL flush and risks the
last fraction of a second of quotes in a crash). Only quote records are appended (see DESIGN.md); orders and claims always use transaction().
"""
import os
import sqlite3
import time
from contextlib import contextmanager

import psycopg
import psycopg_pool

# Every quote is durable before it is returned by default (audit trail: "why was this price charged
# three months ago?" must always be answerable). PostgreSQL group-commits concurrent flushes, so at
# hundreds of quotes/s the cost is small. QUOTE_SYNC_COMMIT=off trades the last fraction of a second
# of quotes after a crash for a little speed.
QUOTE_SYNC_COMMIT = os.environ.get("QUOTE_SYNC_COMMIT", "on").lower()
if QUOTE_SYNC_COMMIT not in ("on", "off"):
    raise ValueError("QUOTE_SYNC_COMMIT must be 'on' or 'off'")

# Errors that mean "the database cannot be reached right now" (the API answers 503).
UNAVAILABLE = (sqlite3.OperationalError, psycopg.OperationalError, psycopg_pool.PoolTimeout)

SCHEMA = [
    """CREATE TABLE IF NOT EXISTS rule_versions (
         version INTEGER PRIMARY KEY, rules TEXT NOT NULL, published_at BIGINT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS active_version (
         id INTEGER PRIMARY KEY CHECK (id = 1), version INTEGER NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS quotes (
         id TEXT PRIMARY KEY, version INTEGER NOT NULL, customer TEXT NOT NULL, cart TEXT NOT NULL,
         blocked TEXT NOT NULL, result TEXT NOT NULL, created_at BIGINT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS orders (
         id TEXT PRIMARY KEY, quote_id TEXT NOT NULL UNIQUE, priced_quote_id TEXT NOT NULL,
         customer TEXT NOT NULL, status TEXT NOT NULL, reserved_at BIGINT NOT NULL,
         expires_at BIGINT NOT NULL, confirmed_at BIGINT, claims TEXT NOT NULL)""",
    "CREATE INDEX IF NOT EXISTS orders_by_customer ON orders (customer, reserved_at)",
    """CREATE TABLE IF NOT EXISTS returns (
         order_id TEXT NOT NULL, line INTEGER NOT NULL, qty INTEGER NOT NULL, refunded BIGINT NOT NULL,
         PRIMARY KEY (order_id, line))""",
    """CREATE TABLE IF NOT EXISTS returned_units (
         order_id TEXT NOT NULL, unit TEXT NOT NULL, refund BIGINT NOT NULL, PRIMARY KEY (order_id, unit))""",
    "INSERT INTO rule_versions VALUES (0, '[]', 0) ON CONFLICT DO NOTHING",
    "INSERT INTO active_version VALUES (1, 0) ON CONFLICT DO NOTHING",
]


class _Tx:
    def __init__(self, conn, postgres):
        self.conn, self.postgres = conn, postgres

    def run(self, sql, args=()):
        return self.conn.execute(sql.replace("?", "%s") if self.postgres else sql, args)

    def one(self, sql, args=()):
        return self.run(sql, args).fetchone()

    def all(self, sql, args=()):
        return self.run(sql, args).fetchall()


class Database:
    def __init__(self, url, pool_size=10):
        self.postgres = url.startswith(("postgres://", "postgresql://"))
        if self.postgres:
            self.pool = psycopg_pool.ConnectionPool(url, min_size=2, max_size=pool_size, timeout=10, open=True)
            self.fast = psycopg_pool.ConnectionPool(url, min_size=2, max_size=pool_size, timeout=10, open=True,
                                       kwargs={"autocommit": True, "options": f"-c synchronous_commit={QUOTE_SYNC_COMMIT}"})
            self.pool.wait(timeout=60)
            self.fast.wait(timeout=60)
        else:
            self.path = url
            with sqlite3.connect(self.path) as conn:
                conn.execute("PRAGMA journal_mode=WAL")
        self._create_schema()

    def _create_schema(self):
        for attempt in range(30):              # replicas may start before the database accepts writes
            try:
                with self.transaction(write=True, lock="schema") as tx:
                    for statement in SCHEMA:
                        tx.run(statement)
                    if self.postgres and tx.one("SELECT 'lz4' = ANY(enumvals) FROM pg_settings "
                                                "WHERE name = 'default_toast_compression'")[0]:
                        # Quote records are ~10 KB of JSON; lz4 compresses them several times
                        # faster than the default pglz, which matters at hundreds of quotes/s.
                        tx.run("ALTER TABLE quotes ALTER COLUMN cart SET COMPRESSION lz4, "
                               "ALTER COLUMN result SET COMPRESSION lz4")
                return
            except Exception:
                if attempt == 29:
                    raise
                time.sleep(1)

    @contextmanager
    def transaction(self, write=False, lock=None):
        """Commit on success, roll back on any error. `lock` serialises writers per key."""
        if self.postgres:
            with self.pool.connection() as conn:          # psycopg commits / rolls back on exit
                tx = _Tx(conn, True)
                if lock is not None:
                    tx.run("SELECT pg_advisory_xact_lock(hashtextextended(?, 0))", (lock,))
                yield tx
            return
        conn = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        try:
            conn.execute("PRAGMA synchronous = NORMAL")    # SQLite is the dev/test backend
            conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            try:
                yield _Tx(conn, False)
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            conn.execute("COMMIT")
        finally:
            conn.close()                                   # an unfinished transaction rolls back

    def query(self, sql, args=()):
        """Rows of one read statement, in one round trip."""
        if self.postgres:
            with self.fast.connection() as conn:
                return conn.execute(sql.replace("?", "%s"), args).fetchall()
        with self.transaction() as tx:
            return tx.all(sql, args)

    def append(self, sql, args=()):
        """One insert that does not wait for the disk flush (quote records only).
        Returns the number of rows written (a guarded insert may write none)."""
        if self.postgres:
            with self.fast.connection() as conn:
                return conn.execute(sql.replace("?", "%s"), args).rowcount
        with self.transaction(write=True) as tx:
            return tx.run(sql, args).rowcount

    def close(self):
        if self.postgres:
            self.pool.close()
            self.fast.close()
