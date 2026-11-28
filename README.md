# P3: Promotion and Pricing Engine with Best-Price Stacking

[![CI/CD](https://github.com/Shriyashetty0510/Shriya_P3_Promotion_Engine/actions/workflows/ci.yml/badge.svg)](https://github.com/Shriyashetty0510/Shriya_P3_Promotion_Engine/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/Python-3.13-3776AB?logo=python&logoColor=white)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-16-4169E1?logo=postgresql&logoColor=white)
![Docker](https://img.shields.io/badge/Docker-Enabled-2496ED?logo=docker&logoColor=white)
![Coverage](https://img.shields.io/badge/Local%20Coverage-94%25-brightgreen)
![Latency](https://img.shields.io/badge/CI%20p95-8.8ms-brightgreen)
![Load](https://img.shields.io/badge/CI%20Load-200%20req%2Fs-brightgreen)

A pricing service for a 50-branch restaurant chain. Marketing publishes promotion rules as JSON (no release needed). For every cart the engine returns the **lowest valid total**, deterministically, with a trace of every rule applied or rejected and why.

* Rule sets are **versioned** and switch atomically on every replica.
* Any quote can be **replayed** later under its own version and gives the identical result.
* **Once-per-30-days** and **Nth-visit** offers hold across replicas, even under concurrent redemption.
* Discounts are spread over lines and units **to the cent**; partial returns refund exactly what was paid.

**Design document:** [DESIGN.pdf](DESIGN.pdf) (2 pages; the same content with diagrams is in [DESIGN.md](DESIGN.md)). It covers assumptions, component diagram, data model, consistency, failure handling and what was left out.

## 1. Run it

Requires Docker with Compose. From this folder:

```bash
docker compose up --build            # PostgreSQL 16 + two API replicas
docker compose run --rm harness      # golden pack, invariant checks, load test against both replicas
```

| What | Where |
|---|---|
| Replica 1 | http://127.0.0.1:8001 (interactive API docs: `/docs`) |
| Replica 2 | http://127.0.0.1:8002 |
| Stop and wipe data | `docker compose down -v` |

Run a single harness script with `docker compose run --rm harness python -m harness.run_golden` (or `check_invariants`, `load_test`). The harness exits non-zero if a check fails; the load test also fails if p95 is 50 ms or more, so on a slow or busy machine run the first two scripts on their own.

### Try it by hand
(PowerShell users: type `curl.exe`.)

```bash
curl -X POST http://127.0.0.1:8001/versions -H "Content-Type: application/json" -d '{"rules": [
  {"id": "X", "type": "buy_x_get_y", "buy": {"sku": "shirt", "qty": 2}, "get": {"sku": "cap"}},
  {"id": "Y", "type": "percent_off", "target": {"sku": "shirt"}, "percent": 40}]}'

curl -X POST http://127.0.0.1:8002/quotes -H "Content-Type: application/json" -d '{"cart": {"lines": [
  {"sku": "shirt", "category": "tops", "price": 2000, "qty": 2},
  {"sku": "cap", "category": "hats", "price": 1000, "qty": 1}]}}'
```

Expected: `"total": 3400`; rule `Y` is applied (saving 1600) and rule `X` is rejected with reason `worse_total`. A greedy engine would take the free cap and charge 4000. The version was published on replica 1 and the cart priced on replica 2, so this also shows that versions are shared.

## 2. Run the tests (no Docker needed)

```bash
python -m venv .venv && . .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
python -m pytest -q                                  # runs on SQLite
TEST_POSTGRES_URL=postgresql://user:pw@host/scratch_db python -m pytest -q   # also the service tests on PostgreSQL (this wipes that database)
python -m harness.bench_engine                       # engine-only latency, no HTTP or database
python -m harness.bench_dense                        # same, with rules packed onto few categories
```

What the tests cover, focused on the hard part (best price) and on consistency:

| Layer | What it proves |
|---|---|
| **Brute-force oracle** (`test_engine_oracle`, `test_order_rules`) | The engine's discount equals an independent exhaustive search on thousands of random tiny carts: all rule types, exclusive groups, priorities, stacking, binding spend thresholds. |
| **Golden pack** (`harness/golden_carts.json`, `test_golden_pack`) | 40 carts with hand-computed totals, 8 of them traps where greedy gives the wrong price. |
| **Property tests** (Hypothesis) | Exact-sum spreading, refunds never exceed payment, results do not depend on rule order. |
| **Service tests** | Atomic publish, replay, once-per-30-days under concurrency, reservation expiry, idempotent redeem, returns. |
| **API tests** | Status codes and error mapping. |

Tests that need PostgreSQL are skipped unless `TEST_POSTGRES_URL` is set. CI (`.github/workflows/ci.yml`) runs the test suite with PostgreSQL, then brings up the compose stack and runs the golden pack and invariant checks over HTTP.

## 3. Configuration

All settings are environment variables with safe defaults (set in `compose.yaml`).

| Variable | Default | Meaning |
|---|---|---|
| `DATABASE_URL` | `promo.db` (SQLite) | PostgreSQL URL in Docker. A file path selects SQLite for local runs. |
| `WEB_CONCURRENCY` | 4 | Worker processes per replica. Lower it on a machine with few cores. |
| `WORKER_THREADS` | 4 | Concurrent requests per worker process. |
| `DB_POOL_SIZE` | 8 (4 in compose) | Connections per pool; there are two pools per worker. |
| `RESERVATION_TTL_SECONDS` | 300 | How long a redeemed order holds its customer-limited offers. |
| `QUOTE_TTL_SECONDS` | 900 | How long after quoting a quote can still be redeemed. |
| `QUOTE_SYNC_COMMIT` | `on` | `off` returns quotes before the disk flush: faster, but a crash can lose just-issued quotes (never orders or claims). |
| `PROMO_MILP` | `on` | `off` disables the integer-program solver for dense rule sets. |

## 4. API

| Method and path | What it does |
|---|---|
| `GET /health` | Liveness and the active version. |
| `POST /versions` `{rules}` | Validate and publish a rule set atomically. Returns `{version}`. Invalid input gives 400 and nothing is published. |
| `GET /versions/active`, `GET /versions/{v}` | The active version; a version's canonical rules. |
| `POST /quotes` `{cart, customer?}` | Price a cart (claims nothing). Returns `quote_id`, totals, `line_discounts`, `applied`, `rejected`, `version`, `optimal`. |
| `GET /quotes/{id}` | The stored quote. |
| `GET /quotes/{id}/replay?full_trace=` | Reprice under the quote's own version. `matches` must be true. |
| `POST /quotes/{id}/redeem` | Reserve an order and its customer-limited offers (idempotent per quote). |
| `GET /orders/{id}` | The order and its current status. |
| `POST /orders/{id}/confirm`, `/cancel` | End the reservation. An abandoned reservation simply expires. |
| `POST /orders/{id}/returns` `{line, qty}` or `{units: ["shirt#2"]}` | Partial return of a confirmed order. Refund = what was actually paid for those units. If the remaining units no longer reach a spend threshold the order used, that order-level discount is clawed back whole. Refunds are cumulative and never exceed what was paid. |
| `POST /simulations` `{rules, start, end}` | What confirmed orders in [start, end) would have cost under a draft rule set. |

Errors: `400` invalid input, `404` unknown id, `409` wrong state (for example confirming an expired reservation), `503` database unavailable.

### Rule format
Every rule has `id` and `type`, and optionally `priority` (higher wins ties), `exclusive_group` (one rule per group per cart), `stackable` (percent/fixed item rules and spend thresholds) and `condition`. Money is integer minor units.

| `type` | Fields | Example |
|---|---|---|
| `percent_off` / `fixed_off` | `target` (`{"sku"}` or `{"category"}`), `percent` / `amount` per unit | 20% off pizzas |
| `buy_x_get_y` | `buy`, `get` (`{sku or category, qty}`), `get_percent` (default 100) | buy 2 pizzas, cheapest of 3 free |
| `bundle_price` | `items` (list of `{sku or category, qty}`), `price` | main + side + drink for 12.00 |
| `spend_threshold` | `min_spend`, `amount` or `percent` (order level); optional `stackable: true` | 5.00 off orders of 50.00+ |
| `nth_visit` | `nth`, `amount` or `percent`, `min_spend` (order level) | 3rd visit this month: 20% off |
| `once_per_30_days` | `amount` or `percent`, `min_spend` (order level) | welcome offer |

`"condition": {"type": "once_per_30_days"}` or `{"type": "nth_visit", "nth": 3}` attaches a customer limit to any rule. Limits: carts up to 100 lines and 500 units, rule sets up to 5,000 rules. The stacking, tie-break and rounding policy is in DESIGN section 1.

## 5. What was verified

These results were produced by the author during development; the commands to reproduce them are in section 2 and in the harness.

| Check | Result |
|---|---|
| 40-cart golden pack, in pytest and over HTTP on both replicas | 40/40; a plain greedy implementation fails all 8 trap carts |
| Engine vs independent brute force, random tiny carts | 2,800 carts, 0 differences; deliberately planted bugs are caught |
| Multiple order-level promotions vs brute force | 0 differences (order rules alone, and item discounts traded against thresholds) |
| Same cart priced 1,000 times (engine, and over HTTP across replicas) | one identical result |
| Publish while 200 quotes are in flight on two replicas | every quote priced by exactly one version; later quotes use the new one; replays identical |
| 200 concurrent redemptions of a once-per-30-days offer for one customer, two replicas, PostgreSQL | exactly 1 winner; 199 priced without the offer, reason in the trace |
| Discount sum | line discounts add up to the discount for every quote and order in tests and harness runs |
| Engine latency, 500 rules over 40 categories, 30-line carts | p50 about 2 ms, p95 about 4 ms, all carts proven optimal |
| Load target (200 quotes/s for 20 s, 30-line carts, 500 rules, p95 under 50 ms), 2-core sandbox, PostgreSQL + two replicas | p95 5.6 and 6.4 ms in two runs, 0 errors |
| Same load on a **1-core** sandbox shared with the load generator | p95 **434 ms** (CPU saturation of one core; the fix is cores via `WEB_CONCURRENCY`, not code) |
| `docker compose up --build` then the harness against the compose stack | passed on the author's Windows laptop; CI repeats it on every push |

Latency depends heavily on the host. On a busy 4-core laptop the target was met in quiet runs and missed in others because of machine-wide stalls. Replicas are stateless, so capacity scales by adding cores or replicas.

## 6. Known limits

* **Dense rule sets.** If the same 500 rules sit on only a few categories (3 to 20), most rules apply to every cart. Components with more than 120 candidate patterns are solved exactly by an integer program (`engine/milp.py`, needs scipy), which is proven optimal at 10 and 20 categories. At 3 to 6 categories pattern generation is capped at 800 per cart, so those carts are flagged `"optimal": false`: the result is still deterministic and exact-sum, but measured about 1% above the best total on average (worst case a few percent; one early measurement showed about 11%). Engine-only p95 there is 21 to 37 ms (`python -m harness.bench_dense`).
* **Spend-threshold searches** use a bounded fallback. A stackable order rule that shares an exclusive group with item rules can be priced slightly above the best possible.
* Stackable item promotions are per-unit percent/fixed only. Stackable bundles and buy-X-get-Y are not supported.
* Quotes are durable before they are returned (`QUOTE_SYNC_COMMIT=on`); see section 3 for the trade-off of turning it off.
* Replica clocks are trusted for the 30-day window and the calendar month (UTC).
* No authentication, rate limiting, tax or multi-currency. The customer-history simulator rebuilds history from 32 days before the window and assumes the same orders would have been placed.

## 7. With another week

1. A count-based model for category-slot bundles (3 to 6 categories) instead of enumerated patterns, so dense carts are proven optimal.
2. Compile a new rule version in every worker as soon as it is published (LISTEN/NOTIFY), so the first quotes after a publish skip the compile.
3. Price in a process pool or a compiled core so one heavy cart never delays others on the same worker.
4. Quote retention and partitioning, metrics (latency, budget hits) and tracing.

## 8. Project layout

```
engine/    pure pricing: rules, index, candidates, search, milp, pricing, eligibility, spread, returns
app/       service.py (versions, quotes, redemption, returns, simulation), db.py, api.py (FastAPI), serve.py (workers)
tests/     unit, oracle, property, golden, service (SQLite + optional PostgreSQL) and API tests
harness/   golden pack, invariant checks, load test, benchmarks, data generator
docs/      diagram sources and images used by DESIGN.md
DESIGN.pdf DESIGN.md  compose.yaml  Dockerfile  .github/workflows/ci.yml
```
