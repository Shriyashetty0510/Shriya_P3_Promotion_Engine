"""HTTP API. Thin on purpose: validation and pricing live in the engine, state in the service.

Endpoints are plain `def`, so FastAPI runs them on its thread pool; responses are
serialised once with orjson (the trace can be large, and FastAPI's generic encoder
would walk it again).

The thread pool is kept small (WORKER_THREADS, default 4 per worker process). Pricing is
CPU-bound Python: a few threads keep the CPU busy while another waits on the database,
but dozens of threads only fight over the interpreter lock, and measured throughput then
drops (one replica: 182 quotes/s with 4 concurrent requests, 102/s with 16). Requests
beyond the limit wait cheaply in the event loop instead.
"""
import os
from contextlib import asynccontextmanager

import anyio
import orjson
from fastapi import Body, FastAPI
from fastapi.responses import Response

from app.db import UNAVAILABLE, Database
from app.service import Conflict, NotFound, PromoService
from engine import CartError, RuleError


@asynccontextmanager
async def lifespan(app):
    anyio.to_thread.current_default_thread_limiter().total_tokens = int(os.environ.get("WORKER_THREADS", 4))
    db = Database(os.environ.get("DATABASE_URL", "promo.db"), pool_size=int(os.environ.get("DB_POOL_SIZE", 8)))
    app.state.service = PromoService(db, reservation_ttl=int(os.environ.get("RESERVATION_TTL_SECONDS", 300)),
                                     quote_ttl=int(os.environ.get("QUOTE_TTL_SECONDS", 900)))
    yield
    db.close()


app = FastAPI(title="P3 promotion and pricing engine", lifespan=lifespan)


def _reply(value, status=200):
    return Response(orjson.dumps(value), status_code=status, media_type="application/json")


def _call(status, fn, *args):
    try:
        return _reply(fn(*args), status)
    except (RuleError, CartError, ValueError) as error:
        return _reply({"error": str(error)}, 400)
    except NotFound as error:
        return _reply({"error": str(error)}, 404)
    except Conflict as error:
        return _reply({"error": str(error)}, 409)
    except UNAVAILABLE as error:          # fail closed: never price without the authoritative version
        return _reply({"error": f"database unavailable: {type(error).__name__}"}, 503)


def _service():
    return app.state.service


@app.get("/health")
def health():
    return _call(200, lambda: {"status": "ok", "active_version": _service().active_version()})


@app.post("/versions")
def publish(body: dict = Body(...)):
    """Publish a rule set atomically; every later quote on every replica uses it."""
    return _call(201, lambda: {"version": _service().publish(body.get("rules"))})


@app.get("/versions/active")
def active_version():
    return _call(200, lambda: {"version": _service().active_version()})


@app.get("/versions/{version}")
def get_version(version: int):
    return _call(200, lambda: {"version": version, "rules": _service().rules_of(version)})


@app.post("/quotes")
def quote(body: dict = Body(...)):
    """Price a cart (read-only: nothing is claimed). Body: {"cart": {...}, "customer": "c-1"}."""
    return _call(201, _service().quote, body.get("cart"), body.get("customer") or "")


@app.get("/quotes/{quote_id}")
def get_quote(quote_id: str):
    return _call(200, _service().get_quote, quote_id)


@app.get("/quotes/{quote_id}/replay")
def replay(quote_id: str, full_trace: bool = False):
    """Reprice under the quote's own rule version; `matches` must be true."""
    return _call(200, _service().replay, quote_id, full_trace)


@app.post("/quotes/{quote_id}/redeem")
def redeem(quote_id: str):
    """Reserve the order and its customer-limited offers. Idempotent per quote."""
    return _call(200, _service().redeem, quote_id)


@app.get("/orders/{order_id}")
def get_order(order_id: str):
    return _call(200, _service().get_order, order_id)


@app.post("/orders/{order_id}/confirm")
def confirm(order_id: str):
    return _call(200, _service().confirm, order_id)


@app.post("/orders/{order_id}/cancel")
def cancel(order_id: str):
    return _call(200, _service().cancel, order_id)


@app.post("/orders/{order_id}/returns")
def return_items(order_id: str, body: dict = Body(...)):
    """Partial return. Body: {"line": 0, "qty": 1} or {"units": ["shirt#2"]}."""
    return _call(200, _service().return_items, order_id, body.get("line"), body.get("qty"), body.get("units"))


@app.post("/simulations")
def simulate(body: dict = Body(...)):
    """Body: {"rules": [...draft...], "start": unix_seconds, "end": unix_seconds}."""
    return _call(200, _service().simulate, body.get("rules"), body.get("start"), body.get("end"))
