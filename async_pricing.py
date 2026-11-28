"""Async PostgreSQL quote path; authoritative version read precedes pure pricing.
SQLite fallback uses bounded executor via asyncio.to_thread for local verification.
"""
import asyncio
import json
import time
import uuid
from service import dump
from dataclasses import dataclass
from collections import OrderedDict

@dataclass(frozen=True)
class PricingContext:
    """Pinned authoritative inputs; never an assertion of future eligibility."""
    index: object
    blocked: frozenset
    customer: str
    captured_at: int

from engine.index import RuleIndex

class AsyncPricing:
    def __init__(self, store):
        self.store = store
        self.pool = None
        self.compile_lock = asyncio.Lock()
        self.queue = None
        self.writer_task = None
        self.prepared = OrderedDict()
        self.context_ttl = 10.0
        self.context_limit = 256

    async def start(self):
        self.queue = asyncio.Queue(maxsize=2048)
        self.writer_task = asyncio.create_task(self.writer())
        if self.store.pg:
            from psycopg_pool import AsyncConnectionPool
            self.pool = AsyncConnectionPool(self.store.url, min_size=2, max_size=16, open=False, timeout=5)
            await self.pool.open()
            await self.pool.wait()

    async def close(self):
        if self.writer_task is not None:
            await self.queue.put(None)
            await self.writer_task
        if self.pool is not None:
            await self.pool.close()

    async def writer(self):
        while True:
            item = await self.queue.get()
            if item is None: return
            batch = [item]
            await asyncio.sleep(.001)
            stop = False
            while len(batch) < 64 and not self.queue.empty():
                item = self.queue.get_nowait()
                if item is None:
                    stop = True
                    break
                batch.append(item)
            try:
                rows = [r for r, f in batch]
                if self.pool is not None:
                    async with self.pool.connection() as c:
                        async with c.cursor() as cur:
                            await cur.executemany('INSERT INTO quotes VALUES (%s,%s,%s,%s,%s,%s,%s)', rows)
                else:
                    def save():
                        with self.store.tx() as c:
                            c.executemany('INSERT INTO quotes VALUES (?,?,?,?,?,?,?)', rows)
                    await asyncio.to_thread(save)
            except Exception as exc:
                for _, f in batch:
                    if not f.done(): f.set_exception(exc)
            else:
                for _, f in batch:
                    if not f.done(): f.set_result(None)
            if stop: return

    async def inputs(self, customer, now, expected=None):
        if self.pool is None:
            def read():
                with self.store.tx(False) as c:
                    idx = self.store.snapshot(c)
                    if expected is not None and idx.version != expected:
                        raise RuntimeError('requested version is not active')
                    return idx, self.store.eligible(c, idx, customer, now)
            return await asyncio.to_thread(read)
        async with self.pool.connection() as c:
            # One statement pins version and customer history to one MVCC snapshot.
            cur = await c.execute("SELECT a.version, COALESCE((SELECT json_agg(json_build_array(status,created,expires,claims)) FROM orders WHERE customer=%s AND %s<>'' AND status IN ('confirmed','reserved')), '[]'::json) FROM active a WHERE id=1", (customer,customer))
            version, rows = await cur.fetchone()
            if expected is not None and version != expected:
                raise RuntimeError('requested version is not active')
            if version not in self.store.cache:
                async with self.compile_lock:
                    if version not in self.store.cache:
                        cur = await c.execute('SELECT rules FROM versions WHERE id=%s',(version,))
                        raw = (await cur.fetchone())[0]
                        self.store.cache[version] = await asyncio.to_thread(RuleIndex,json.loads(raw),version)
            idx = self.store.cache[version]
        return idx, self.store.eligible_rows(idx,customer,now,rows)

    async def prepare(self, customer='', expected=None):
        now = int(time.time())
        idx, blocked = await self.inputs(customer, now, expected)
        return PricingContext(idx, frozenset(blocked), customer, now)

    async def open_context(self, customer='', expected=None):
        """Prepare a short-lived, replica-local, indicative pricing session."""
        context = await self.prepare(customer, expected)
        now = time.monotonic()
        while self.prepared and next(iter(self.prepared.values()))[0] <= now:
            self.prepared.popitem(last=False)
        while len(self.prepared) >= self.context_limit:
            self.prepared.popitem(last=False)
        token = uuid.uuid4().hex
        self.prepared[token] = (now + self.context_ttl, context)
        return {'context_id': token, 'version': context.index.version,
                'captured_at': context.captured_at, 'expires_in_seconds': self.context_ttl,
                'indicative': True}

    async def preview_context(self, cart, token, customer='', expected=None):
        entry = self.prepared.get(token)
        if entry is None or entry[0] <= time.monotonic():
            self.prepared.pop(token, None)
            raise KeyError('pricing context expired or unavailable on this replica')
        context = entry[1]
        if context.customer != customer or (expected is not None and expected != context.index.version):
            raise ValueError('pricing context does not match customer or version')
        result = await asyncio.to_thread(self.evaluate, cart, context)
        return {**result, 'indicative': True, 'captured_at': context.captured_at}

    @staticmethod
    def evaluate(cart, context):
        # No store instance, connection, network or persistence is needed here.
        from service import Store
        return Store.calculate(cart, context.index, context.blocked)

    async def price(self, cart, customer='', expected=None, durable=True):
        context = await self.prepare(customer, expected)
        idx, blocked, now = context.index, context.blocked, context.captured_at
        result = await asyncio.to_thread(self.evaluate, cart, context)
        if not durable:
            return result
        qid = str(uuid.uuid4())
        row = (qid,idx.version,dump(cart),dump(sorted(blocked)),dump(result),customer,now)
        if self.queue is not None:
            f = asyncio.get_running_loop().create_future()
            await self.queue.put((row,f))
            await f
        elif self.pool is not None:
            async with self.pool.connection() as c:
                await c.execute('INSERT INTO quotes VALUES (%s,%s,%s,%s,%s,%s,%s)',row)
            # Pool context commits before acknowledging.
        else:
            def save():
                with self.store.tx() as c:
                    self.store.run(c,'INSERT INTO quotes VALUES (?,?,?,?,?,?,?)',row)
            await asyncio.to_thread(save)
        return {'id':qid,**result}
