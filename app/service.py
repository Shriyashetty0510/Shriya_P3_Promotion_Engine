"""The promotion service: the pure engine plus versions, quotes, redemption and returns.

  publish   One transaction inserts an immutable rule version and moves the single
            active-version pointer, so the switch is atomic for every replica: a
            quote reads the pointer once and prices with exactly that version.
  quote     Price in memory with the compiled index of the version last seen active,
            and store the quote (version, eligibility decision, result) only if that
            version is still active at insert time; otherwise reread and reprice.
            Quoting claims nothing.
  replay    Reprice a stored quote under its own version and stored eligibility.
  redeem    Under a per-customer lock: re-check eligibility, reprice, and reserve
            the order with its once-per-30-days / Nth-visit claims for
            `reservation_ttl` seconds.
  confirm / cancel   End the reservation. An abandoned one simply expires: expired
            reservations stop counting, so its claim comes back with no job or call.
"""
import threading
import time
import uuid
from collections import OrderedDict

import orjson

from engine import RuleIndex, blocked_rules, normalize_rules, price_cart, refund_amount
from engine.returns import refund_entitlement, unit_table
from engine.rules import normalize_cart

HISTORY_WINDOW = 32 * 24 * 3600   # enough for a 30-day window and the current calendar month


class NotFound(LookupError):
    pass


class Conflict(Exception):
    pass


def dumps(value):
    """Canonical JSON text (sorted keys, no spaces) for storage."""
    return orjson.dumps(value, option=orjson.OPT_SORT_KEYS).decode()


class PromoService:
    def __init__(self, db, clock=time.time, reservation_ttl=300, quote_ttl=900, cached_versions=32):
        self.db = db
        self.clock = clock
        self.reservation_ttl = reservation_ttl
        self.quote_ttl = quote_ttl
        self.cached_versions = cached_versions
        self._indexes = OrderedDict()           # version -> compiled RuleIndex (immutable)
        self._lock = threading.Lock()
        self._active = None                     # last version this process saw active (a hint)
        self._compiling = {}                    # version -> lock held by the thread compiling it

    def now(self):
        return int(self.clock())

    # ---------- rule versions ----------

    def publish(self, rules):
        rules = normalize_rules(rules)          # invalid -> RuleError, nothing published
        with self.db.transaction(write=True, lock="publish") as tx:
            version = tx.one("SELECT MAX(version) FROM rule_versions")[0] + 1
            tx.run("INSERT INTO rule_versions VALUES (?, ?, ?)", (version, dumps(rules), self.now()))
            tx.run("UPDATE active_version SET version = ? WHERE id = 1", (version,))
        self._remember(RuleIndex(rules, version))
        return version

    def active_version(self):
        return self.db.query("SELECT version FROM active_version WHERE id = 1")[0][0]

    def rules_of(self, version):
        return self.index(version).rules

    def index(self, version, tx=None):
        """The compiled rule set of a version: loaded and compiled once per process. When
        several requests need a new version at once, one compiles it and the others wait."""
        with self._lock:
            if version in self._indexes:
                self._indexes.move_to_end(version)
                return self._indexes[version]
            compiling = self._compiling.setdefault(version, threading.Lock())
        with compiling:
            with self._lock:
                if version in self._indexes:
                    return self._indexes[version]
            run = self.db.query if tx is None else tx.all
            rows = run("SELECT rules FROM rule_versions WHERE version = ?", (version,))
            if not rows:
                raise NotFound(f"rule version {version} does not exist")
            index = self._remember(RuleIndex(orjson.loads(rows[0][0]), version))
        with self._lock:
            self._compiling.pop(version, None)
        return index

    def _remember(self, index):
        with self._lock:
            self._indexes[index.version] = index
            self._indexes.move_to_end(index.version)
            while len(self._indexes) > self.cached_versions:
                self._indexes.popitem(last=False)
        return index

    # ---------- quotes ----------

    @staticmethod
    def _history(run, customer, now):
        """The customer's recent orders as eligibility history; `run` executes the query."""
        if not customer:
            return []
        rows = run("SELECT status, reserved_at, expires_at, claims FROM orders "
                   "WHERE customer = ? AND reserved_at > ? AND status <> 'cancelled'",
                   (customer, now - HISTORY_WINDOW))
        return [(status, at, expires, tuple(orjson.loads(claims))) for status, at, expires, claims in rows]

    def quote(self, cart, customer=""):
        """Price a cart and record the quote, normally in one database round trip.

        The worker prices with the version it last saw active, and the quote is recorded
        only if that version is *still* the active one when the insert runs (a guarded
        INSERT ... SELECT ... WHERE). After a publish the guard fails once: the worker
        rereads the pointer and prices again. So the insert is the moment the quote
        happens, every returned quote used the version active at that moment, and no
        quote ever mixes versions."""
        now = self.now()
        cart = {"lines": normalize_cart(cart)}
        cart_json, version = dumps(cart), self._active
        for _ in range(3):
            if version is None:
                version = self.active_version()
            index = self.index(version)
            history = self._history(self.db.query, customer, now) if index.conditioned else []
            blocked = blocked_rules(index.conditioned, customer, history, now)
            result = price_cart(cart, index, blocked)      # pure, in memory: no database here
            quote_id = str(uuid.uuid4())
            # A quote claims nothing, so it need not wait for the disk flush: a database crash
            # can lose a just-issued quote (the till re-quotes), never an order or a claim.
            recorded = self.db.append(
                "INSERT INTO quotes SELECT ?, ?, ?, ?, ?, ?, ? "
                "WHERE (SELECT version FROM active_version WHERE id = 1) = ?",
                (quote_id, version, customer, cart_json, dumps(blocked), dumps(result), now, version))
            if recorded:
                self._active = version
                return {"quote_id": quote_id, "customer": customer, **result}
            version = None                                   # a publish happened: reread, reprice
        raise Conflict("rule versions are changing too fast to quote; try again")

    def _load_quote(self, quote_id, tx=None):
        sql = "SELECT version, customer, cart, blocked, result, created_at FROM quotes WHERE id = ?"
        rows = (self.db.query if tx is None else tx.all)(sql, (quote_id,))
        if not rows:
            raise NotFound(f"quote {quote_id} does not exist")
        version, customer, cart, blocked, result, created_at = rows[0]
        return {"version": version, "customer": customer, "cart": orjson.loads(cart),
                "blocked": orjson.loads(blocked), "result": orjson.loads(result), "created_at": created_at}

    def get_quote(self, quote_id):
        stored = self._load_quote(quote_id)
        return {"quote_id": quote_id, "customer": stored["customer"], "created_at": stored["created_at"],
                "cart": stored["cart"], **stored["result"]}

    def replay(self, quote_id, full_trace=False):
        """Reprice under the quote's own version and eligibility; `matches` must be true."""
        stored = self._load_quote(quote_id)
        index = self.index(stored["version"])
        again = price_cart(stored["cart"], index, stored["blocked"])
        shown = price_cart(stored["cart"], index, stored["blocked"], full_trace=True) if full_trace else again
        return {"quote_id": quote_id, "matches": again == stored["result"], **shown}

    # ---------- redemption ----------

    @staticmethod
    def _lock_key(customer, quote_id):
        return f"customer:{customer}" if customer else f"quote:{quote_id}"

    def redeem(self, quote_id):
        """Reserve an order for a quote. Idempotent: redeeming a quote twice returns the same order."""
        stored = self._load_quote(quote_id)
        customer, now = stored["customer"], self.now()
        with self.db.transaction(write=True, lock=self._lock_key(customer, quote_id)) as tx:
            existing = tx.one("SELECT id FROM orders WHERE quote_id = ?", (quote_id,))
            if existing:
                return self._order(tx, existing[0], now)
            if now - stored["created_at"] > self.quote_ttl:
                raise Conflict("quote has expired; ask for a new quote")
            index = self.index(stored["version"], tx)
            # Fresh eligibility, read under this customer's lock: authoritative.
            blocked = blocked_rules(index.conditioned, customer, self._history(tx.all, customer, now), now)
            result = price_cart(stored["cart"], index, blocked)
            claims = [a["rule"] for a in result["applied"]
                      if index.rules[index.position[a["rule"]]]["condition"] is not None]
            priced_id, order_id = str(uuid.uuid4()), str(uuid.uuid4())
            tx.run("INSERT INTO quotes VALUES (?, ?, ?, ?, ?, ?, ?)",
                   (priced_id, stored["version"], customer, dumps(stored["cart"]), dumps(blocked), dumps(result), now))
            tx.run("INSERT INTO orders VALUES (?, ?, ?, ?, 'reserved', ?, ?, NULL, ?)",
                   (order_id, quote_id, priced_id, customer, now, now + self.reservation_ttl, dumps(claims)))
            return self._order(tx, order_id, now)

    def _order(self, tx, order_id, now):
        row = tx.one("SELECT quote_id, priced_quote_id, customer, status, reserved_at, expires_at, confirmed_at, "
                     "claims FROM orders WHERE id = ?", (order_id,))
        if row is None:
            raise NotFound(f"order {order_id} does not exist")
        quote_id, priced_id, customer, status, reserved_at, expires_at, confirmed_at, claims = row
        if status == "reserved" and expires_at <= now:
            status = "expired"
        priced = self._load_quote(priced_id, tx)
        return {"order_id": order_id, "quote_id": quote_id, "priced_quote_id": priced_id, "customer": customer,
                "status": status, "reserved_at": reserved_at, "expires_at": expires_at,
                "confirmed_at": confirmed_at, "claims": orjson.loads(claims), **priced["result"]}

    def get_order(self, order_id):
        with self.db.transaction() as tx:
            return self._order(tx, order_id, self.now())

    def _set_status(self, order_id, allowed_from, new_status):
        now = self.now()
        with self.db.transaction() as tx:
            row = tx.one("SELECT customer, quote_id FROM orders WHERE id = ?", (order_id,))
        if row is None:
            raise NotFound(f"order {order_id} does not exist")
        with self.db.transaction(write=True, lock=self._lock_key(*row)) as tx:
            status = self._order(tx, order_id, now)["status"]
            if status != new_status:
                if status not in allowed_from:
                    raise Conflict(f"order is {status}; cannot change it to {new_status}")
                tx.run("UPDATE orders SET status = ?, confirmed_at = ? WHERE id = ?",
                       (new_status, now if new_status == "confirmed" else None, order_id))
            return self._order(tx, order_id, now)

    def confirm(self, order_id):
        return self._set_status(order_id, ("reserved",), "confirmed")

    def cancel(self, order_id):
        return self._set_status(order_id, ("reserved", "expired"), "cancelled")

    # ---------- returns ----------

    def return_items(self, order_id, line=None, qty=None, units=None):
        """Refund returned units of a confirmed order, at what was actually paid for them.

        Either name the units (`units=["shirt#2"]`: exact, a free unit refunds nothing) or give a
        cart line and a quantity (the line's first not-yet-returned units, in unit order). The
        refund is cumulative: paid - cost of the units that stay, so an order-level discount
        is refunded in proportion and is clawed back whole if the remaining units no longer
        reach the rule's spend threshold (see engine/returns.py). Never negative."""
        with self.db.transaction(write=True, lock=f"order:{order_id}") as tx:
            order = self._order(tx, order_id, self.now())
            if order["status"] != "confirmed":
                raise Conflict("only confirmed orders can be returned")
            priced = self._load_quote(order["priced_quote_id"], tx)
            table = unit_table(priced["cart"]["lines"], priced["result"])
            by_id = {u["id"]: u for u in table}
            done = {row[0] for row in tx.all("SELECT unit FROM returned_units WHERE order_id = ?", (order_id,))}
            if units is not None:
                if (not isinstance(units, list) or not units or len(set(units)) != len(units)
                        or any(type(u) is not str or u not in by_id for u in units)):
                    raise ValueError("units must be a non-empty list of distinct unit ids of this order")
                chosen = list(units)
            else:
                if type(line) is not int or type(qty) is not int or not 0 <= line < len(priced["cart"]["lines"]) or qty < 1:
                    raise ValueError("give a cart line index and a positive integer qty, or a list of units")
                chosen = [u["id"] for u in table if u["line"] == line and u["id"] not in done][:qty]
                if len(chosen) < qty:
                    raise ValueError("cannot return more units than were bought")
            if any(u in done for u in chosen):
                raise ValueError("a unit has already been returned")
            index = self.index(priced["version"], tx)
            thresholds = {a["rule"]: index.rules[index.position[a["rule"]]]["min_spend"]
                          for a in priced["result"]["applied"] if a["level"] == "order"}
            refunded = tx.one("SELECT COALESCE(SUM(refund), 0) FROM returned_units WHERE order_id = ?", (order_id,))[0]
            entitled = refund_entitlement(table, priced["result"], thresholds, done | set(chosen))
            refund = max(0, entitled - refunded)
            for i, unit in enumerate(chosen):                      # the refund is booked on the event's first unit
                tx.run("INSERT INTO returned_units VALUES (?, ?, ?)", (order_id, unit, refund if i == 0 else 0))
            gross = sum(by_id[u]["net"] for u in chosen)
        return {"order_id": order_id, "returned_units": chosen, "refund": refund,
                "clawback": max(0, gross - refund), "refunded_total": refunded + refund}

    # ---------- simulation ----------

    def simulate(self, draft_rules, start, end):
        """What would the confirmed orders placed in [start, end) have cost under a draft rule set?

        Each order is repriced with its original cart. Customer conditions are evaluated
        against a counterfactual history built from the draft's own claims, starting
        32 days before the window."""
        if type(start) is not int or type(end) is not int or start >= end:
            raise ValueError("start and end must be unix seconds with start < end")
        index = RuleIndex(draft_rules, version=0)
        with self.db.transaction() as tx:
            rows = tx.all("SELECT o.id, o.customer, o.reserved_at, q.cart, q.result FROM orders o "
                          "JOIN quotes q ON q.id = o.priced_quote_id WHERE o.status = 'confirmed' "
                          "AND o.reserved_at >= ? AND o.reserved_at < ? ORDER BY o.reserved_at, o.id",
                          (start - HISTORY_WINDOW, end))
        history, orders, actual, draft, changed, usage = {}, 0, 0, 0, 0, {}
        for order_id, customer, at, cart, result in rows:
            past = history.setdefault(customer, [])
            priced = price_cart(orjson.loads(cart), index, blocked_rules(index.conditioned, customer, past, at))
            claims = tuple(a["rule"] for a in priced["applied"]
                           if index.rules[index.position[a["rule"]]]["condition"] is not None)
            if customer:
                past.append(("confirmed", at, at, claims))
            if at < start:
                continue
            was = orjson.loads(result)["total"]
            orders, actual, draft = orders + 1, actual + was, draft + priced["total"]
            changed += priced["total"] != was
            for a in priced["applied"]:
                used = usage.setdefault(a["rule"], {"orders": 0, "saving": 0})
                used["orders"] += 1
                used["saving"] += a["saving"]
        return {"orders": orders, "actual_total": actual, "draft_total": draft, "difference": draft - actual,
                "orders_with_different_price": changed, "draft_rule_usage": usage}
