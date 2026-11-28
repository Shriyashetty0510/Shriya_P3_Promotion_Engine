# P3 — Promotion and pricing engine with best-price stacking

Prices every cart for a 50-branch restaurant chain: marketing publishes promotion rules as
JSON (no release needed), the engine returns the **lowest valid total**, deterministically,
with a trace of every rule applied or rejected and why. Rule sets are versioned and switch
atomically on every replica; any quote can be replayed months later under its own version;
once-per-30-days offers hold across replicas; discounts are spread over lines to the cent.

Read **[DESIGN.md](DESIGN.md)** first (hard core, consistency model, failure modes, scope).

## Run it

Requires Docker. From this folder:

```bash
docker compose up --build            # PostgreSQL + two API replicas (4 workers each): http://127.0.0.1:8001 and :8002
docker compose run --rm harness      # golden pack, invariant checks and load test against both replicas
```

`docker compose run --rm harness python -m harness.run_golden` (or `check_invariants`, `load_test`)
runs one harness script. API docs: http://127.0.0.1:8001/docs. Stop and wipe: `docker compose down -v`.

A quote by hand (PowerShell users: type `curl.exe`):

```bash
curl -X POST http://127.0.0.1:8001/versions -H "Content-Type: application/json" -d '{"rules": [
  {"id": "X", "type": "buy_x_get_y", "buy": {"sku": "shirt", "qty": 2}, "get": {"sku": "cap"}},
  {"id": "Y", "type": "percent_off", "target": {"sku": "shirt"}, "percent": 40}]}'
curl -X POST http://127.0.0.1:8002/quotes -H "Content-Type: application/json" -d '{"cart": {"lines": [
  {"sku": "shirt", "category": "tops", "price": 2000, "qty": 2},
  {"sku": "cap", "category": "hats", "price": 1000, "qty": 1}]}}'
```

→ `"total": 3400`, `"applied": [{"rule": "Y", "units": ["shirt#1", "shirt#2"], "saving": 1600, ...}]`,
`"rejected": [{"rule": "X", "reason": "worse_total"}]`, `"version": 1`. Greedy would charge 4000.

## Run the tests (no Docker needed)

```bash
python -m venv .venv && . .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
python -m pytest -q                                   # about 280 tests on SQLite, ~30 s
TEST_POSTGRES_URL=postgresql://user:pw@host/scratch_db python -m pytest -q   # + the service tests on PostgreSQL (wipes that DB)
python -m harness.bench_engine                        # engine-only latency, no HTTP or database
python -m harness.bench_dense                         # same, with the 500 rules packed onto 40 / 20 / 10 / 6 / 3 categories
python -m harness.gap_check                          # how far the default search is from a high-budget reference on dense rule sets
python -m harness.profile_engine                      # where pricing time goes (cProfile)
```

## API

| Method and path | What it does |
|---|---|
| `POST /versions` `{rules}` | Validate and publish a rule set atomically → `{version}`. Invalid → 400, nothing published. |
| `GET /versions/active`, `GET /versions/{v}` | The active version; a version's canonical rules. |
| `POST /quotes` `{cart, customer?}` | Price a cart (claims nothing) → quote with `quote_id`, totals, `line_discounts`, `applied`, `rejected`, `version`, `optimal`. |
| `GET /quotes/{id}` / `GET /quotes/{id}/replay?full_trace=` | The stored quote / repriced under its own version; `matches` must be true. |
| `POST /quotes/{id}/redeem` | Reserve the order and its customer-limited offers for 5 minutes (idempotent per quote). |
| `POST /orders/{id}/confirm`, `/cancel` | End the reservation (an abandoned one simply expires). |
| `POST /orders/{id}/returns` `{line, qty}` or `{units: ["shirt#2"]}` | Partial return: refund = what was actually paid for those units (item promotions and order-level shares per unit, so a free unit refunds 0). By line and qty it takes the line's next unreturned units. If the units that stay no longer reach a spend threshold the order used, that order-level discount is clawed back whole (`clawback` in the reply). Refunds are cumulative and never exceed what was paid. |
| `POST /simulations` `{rules, start, end}` | What confirmed orders placed in [start, end) would cost under a draft rule set. |

Errors: 400 invalid input, 404 unknown id, 409 wrong state (e.g. confirming an expired reservation), 503 database unavailable.

### Rule format

Every rule: `id`, `type`, optional `priority` (int, higher wins ties), `exclusive_group` (one rule per group per cart),
`stackable` (percent/fixed only: applies on top of another promotion), `condition`. Money is integer minor units.

| `type` | Fields | Example |
|---|---|---|
| `percent_off` / `fixed_off` | `target` (`{"sku"}` or `{"category"}`), `percent` / `amount` per unit | 20% off pizzas |
| `buy_x_get_y` | `buy`, `get` (`{sku or category, qty}`), `get_percent` (default 100) | buy 2 pizzas, cheapest of 3 free |
| `bundle_price` | `items` (list of `{sku or category, qty}`), `price` | main + side + drink for 12.00 |
| `spend_threshold` | `min_spend`, `amount` or `percent` (order level); optional `stackable: true` | 5.00 off orders of 50.00+ |
| `nth_visit` | `nth`, `amount` or `percent`, `min_spend` (order level) | 3rd visit this month: 20% off |
| `once_per_30_days` | `amount` or `percent`, `min_spend` (order level) | welcome offer |

`"condition": {"type": "once_per_30_days"}` or `{"type": "nth_visit", "nth": 3}` attaches a customer limit to any rule.
Policies (one non-stackable promotion per unit, one non-stackable order-level promotion per cart plus any number of stackable ones, cheapest-free grouping, tie-breaks,
rounding) are listed in DESIGN.md §2.

## What was verified (and how)

| Check | Result |
|---|---|
| 40-cart golden pack (`harness/golden_carts.json`, hand-computed totals, 8 greedy traps) | 40/40 in pytest and over HTTP on both replicas; a real greedy implementation is shown to fail all 8 traps |
| Engine vs an independent brute force on random tiny carts (all rule types, groups, stacking, thresholds) | 2,800 carts, 0 differences; planted bugs (greedy capped search, wrong bulk mode, ignored groups) are each caught |
| Engine vs the previous (backup) engine on random carts, during development | 12,000 carts on the final code (35,000 more on earlier revisions), identical totals; about 13x faster |
| Property tests (Hypothesis): exact-sum spread, refunds, quote invariants, rule-order invariance | pass (1,000 / 300 / 300 examples) |
| Same cart priced 1,000 times (engine and over HTTP across replicas) | one result |
| Publish mid-load: 200 in-flight quotes on two replicas | each priced by exactly one version; quotes sent after the publish all use it; 200 cross-replica replays identical |
| 200 concurrent redemptions of a once-per-30-days offer by one customer, two replicas, PostgreSQL | exactly 1 winner; 199 priced without it with the reason in the trace |
| Line discounts add up to the discount | every quote and order in every test and harness run |
| `docker compose up --build`, then the golden pack and the invariant checks from the harness container | all pass on the compose stack (PostgreSQL 16, two replicas, 4 workers each) |
| Engine latency, 500 rules spread over 40 categories, 30-line carts, every cart different | p50 2.2 ms, p95 4.1 ms, max 13 ms (300 carts); all proven optimal |
| Load test, native (an earlier, slower build): 200 quotes/s for 20 s, distinct 30-line carts, 500 rules, PostgreSQL, 4 API processes | three runs: p95 16.8 / 53.1 / 18.9 ms, p50 ~10 ms, 0 errors, all optimal |
| Load test, compose stack (final build) on the same laptop | p50 9-11 ms in every run; p95 31-45 ms in the quieter runs, 51-160 ms in most others; at 100 quotes/s p95 35 ms; 0 errors, all optimal: see below |
| Final build, spec load (200 quotes/s for 20 s, 30-line carts, 500 rules, every cart different), native: PostgreSQL 16 + two replicas with 1 worker each, on a 2-core sandbox that also ran the load generator | two runs: p95 5.6 / 6.4 ms, p50 3.5 / 3.9 ms, 0 errors, **0 of 4,000 quotes not proven optimal**; golden pack 40/40, all invariant checks pass, 176 tests pass with the PostgreSQL ones |
| Independent re-run on a **1-core** sandbox (PostgreSQL 16 + two replicas with 2 workers each, load generator on the same core), final build | 100 quotes/s: p95 9.3 ms, p50 4.4 ms, 0 errors. 200 quotes/s: **p95 434 ms**, p50 4.5 ms, 0 errors. Server CPU is ~4 ms per quote (engine ~1.3 ms, the rest HTTP, JSON and the quote insert; PostgreSQL negligible), so 200/s needs ~0.8 core before the load generator's own share: the miss is CPU saturation of one shared core, and the fix is cores (`WEB_CONCURRENCY`), not code. Not re-run on 2+ cores here. |
| Not-proven-optimal quotes on the generated workload (4,000 carts) | 0 (was 4, three of them overcharged by up to $4.33 on a $440 cart): the search budget now follows the cart's size, see Known limits |
| Multiple order-level promotions vs a brute force | order rules alone: 100+ seeds, 0 differences; item discounts traded against order thresholds: 190 seeds, 0 differences |
| Load test, spec settings (earlier build), native: PostgreSQL 16 + two replicas with 1 worker each, **on a single shared CPU core that also ran the load generator** | two runs: p95 28.9 / 36.9 ms, p50 3.8 ms, 0 errors, 4 of 4,000 quotes not proven optimal (all priced correctly or within 1%). With the compose default of 4 workers per replica on that same single core the stack saturated (p95 1.8 s): that is 12 processes on 1 core, not a property of the engine. CPU cost is about 4.1 ms API + 0.5 ms PostgreSQL per quote |

All load numbers come from one Windows laptop (Ryzen 5 7520U: 4 cores, 15 W) that also ran PostgreSQL, the
4-process load generator and desktop apps; during some runs other Docker stacks and a test run were active too.
Profiling the compose stack found and fixed four things: **uneven load** (uvicorn's shared socket pinned the
keep-alive connections, so one of four workers did ~55% of a replica's work and queued; `app/serve.py` now gives
each worker its own `SO_REUSEPORT` socket), **thread thrash** (16 concurrent requests on one replica ran slower
than 4, so `WORKER_THREADS` caps them), **per-quote cost** (one guarded insert instead of two statements, orjson,
lz4 storage, faster engine paths: CPU per quote in the container fell from ~18.5 ms to ~7.6 ms) and **cold
compiles** (one thread compiles a new version; the load test warms every worker before the clock starts). At 200
quotes/s the API now uses about 1.5 of the VM's 8 vCPUs and p50 is ~10 ms. What remains in the tail are short
machine-wide stalls: single seconds where latency jumps to 100-300 ms on both replicas, also seen at 100 quotes/s,
and not lined up with heavy carts or database waits (sampled: no active Postgres backends). So the target is met on
a quiet machine and missed when the host is busy; a dedicated machine or more cores gives headroom, as replicas are
stateless and scale out. `harness/profile_engine.py` shows where pricing time goes.

## Known limits

* **Dense rule sets: solved exactly by an integer program (`engine/milp.py`, needs scipy; `PROMO_MILP=off` disables it).**
  When the 500 rules sit on few categories, the largest independent component of a cart has hundreds of patterns and the
  pure-Python DP cannot finish. Those components (more than 120 patterns) are now solved as a small integer program
  (maximise saving; each unit in at most one pattern; one rule per exclusive group) with HiGHS, single-threaded,
  `mip_rel_gap = 0` and a node limit, so the answer is deterministic and the saving is proven optimal. Measured against an
  independent exact solve of the same patterns (12 carts per row), the old search was **2.2% / 3.6% / 1.9% / 1.5% above the
  best total on average (worst 7.4%)** at 20 / 10 / 6 / 3 categories; the engine now matches it at 20 and 10 categories
  (0.00% gap, `optimal: true`). Dominated patterns (same units, no better saving, no group that matters) are pruned first.
  Cost, engine only, 60 carts per row: p50 / p95 ms = 16 / 53 at 20 categories, 54 / 160 at 10, 55 / 280 at 6, 35 / 56 at 3
  (the 40-category load workload never reaches it: its prices are bit-for-bit identical with and without the integer
  program, p95 3.3 ms). At 6 and 3 categories a cart has thousands of possible bundle fills; pattern generation is still
  capped at 800 per cart (latency), so those carts stay flagged `optimal: false` (the integer program still prices the
  patterns it has, about 1% better than before). Searches capped by a spend threshold keep the bounded fallback (they are
  subset-sum hard and slow in the solver). Ties between equal totals inside an integer-program component are broken by a
  priority-weighted count (deterministic), not by the strict lexicographic vector the DP uses.
  The older description of the bounded search follows; it still applies when scipy is absent or `PROMO_MILP=off`.
* **Rules concentrated on few categories are bounded, not proven optimal.** The latency numbers above use
  500 rules spread over 40 categories, so a 30-line cart touches about 40 rules. If the same 500 rules sit on
  fewer categories, most of them become relevant to every cart and both pattern generation and the exact
  search grow. `python -m harness.bench_dense 400` (engine only, this sandbox, 400 carts per row after a warm-up,
  final code) measured:

  | categories holding the 500 rules | p50 | p95 | p99 | slowest | carts flagged `optimal: false` |
  |---|---|---|---|---|---|
  | 40 (the load-test workload) | 1.7 ms | 3.5 ms | 6.3 ms | 16.6 ms | 0 / 4,000 |
  | 20 | 11.0 ms | 21.4 ms | 25.5 ms | 32.5 ms | 319 / 400 |
  | 10 | 19.1 ms | 31.4 ms | 42.0 ms | 58.6 ms | 400 / 400 |
  | 6 | 25.3 ms | 36.5 ms | 42.1 ms | 49.7 ms | 400 / 400 |
  | 3 | 24.0 ms | 31.5 ms | 37.4 ms | 56.7 ms | 400 / 400 |

  Before the p99 fix the same carts gave p99 = 135 / 49 / 47 / 87 ms (20 / 10 / 6 / 3 categories): the tail was the
  40,000-unit budget (a unit costs 2.6-4.5 us in CPython, so one cart could run 100+ ms). The slowest single carts
  at 10 and 3 categories are still 57-59 ms (one-off outliers, p99 is under 50 ms everywhere). This sandbox has one
  shared CPU and its speed varied up to 3x between runs, so compare ratios, not absolute ms: in a back-to-back CPU-time
  A/B on a slower window, 20 categories went from p99 112-117 ms / slowest 149 ms to p99 39-41 ms / slowest 50 ms,
  while 6 categories was unchanged (p99 43-51 ms before, 47-48 ms after), i.e. borderline at that density.

  Latency is bounded by deterministic work caps (counted as work done, not time, so replays take the same path).
  **The search budget follows the cart**: if the largest independent component of the packing problem has at most
  120 patterns, the cart gets 16,000 work units (`engine.search.NORMAL_BUDGET`), enough to finish exactly (the generated
  workload peaks at ~7,000, the four hardest of 4,000 carts need up to 14,000; a unit now also charges for the size of
  the state, so it tracks real time); a denser cart gets 5,000, because the exact search
  cannot finish there anyway and its fallback must run inside the latency target. A component with more than 250
  patterns skips the exact attempt and goes straight to the fallback (1,500 units per re-solve, and at most 3,000 for all re-solves of one cart: `FALLBACK_POOL`). Pattern generation
  allows at most 300 candidates per rule and 800 per cart. Bundles and buy-X-get-Y rules share the 800 **best-first**:
  they are ranked by a cheap upper bound on what one application could save on this cart
  (`engine.candidates.rule_bound`), so a low-value rule that comes first in priority order cannot use up the budget
  before a valuable one is built. Percent/fixed rules are cheap and never counted. Past a cap the engine returns the
  best of a bounded re-solve and greedy, flagged `"optimal": false`: still deterministic, replays match and line
  discounts sum exactly, but not proven lowest. Quality against a high-budget reference run (60,000 patterns,
  150,000 moves) on 30 carts per row: average total +0.6% (20 categories), +0.0% (10), +0.9% (6), +0.6% (3); worst
  single cart +4.3% / 0% / 0% / 0% in the last re-measurement (after the p99 fix: 20 categories +0.65% average vs +0.61% before); an earlier measurement saw up to +11% on one cart (DESIGN.md). `python -m harness.gap_check` now reproduces the comparison (default budget vs a 200,000-unit reference, 20 carts per setting): at 20 categories 7 of 20 carts were above the reference, mean +0.81%, worst +4.08%; at 10 / 6 / 3 categories 0 of 20, but the reference could not prove optimality there either, so these are lower bounds. The earlier "+11%" was a single-cart observation that this script has not reproduced; treat the worst case as "a few percent, up to about 11% observed" on dense rule sets.
  p99 is under 50 ms at every density tested on this sandbox (not guaranteed on slower hardware).
  A dense meal-deal cart (`harness.bench_engine`) takes about 7-12 ms, and the 8 x 3 case still matches the exact optimum.
* **Order-level promotions.** Non-stackable order rules exclude each other (the best total wins, as before). A
  `spend_threshold` rule with `"stackable": true` applies on top, together with any other stackable ones; each
  threshold is tested on the value left after item promotions, each rule takes its percent or amount from what the
  rules before it left (canonical order), and of one exclusive group only one applies. The engine trades item savings
  against thresholds (it will give up a small item discount to qualify for a bigger order discount) and is checked
  against a brute force. Limit: a stackable order rule whose exclusive group is also used by item rules is only
  considered as the rule the item search is restricted for, so two such rules interacting with the same item group can
  be priced slightly above the best possible. Stackable *item* promotions are still per-unit percent/fixed only.
* Quotes are durable before they are returned (`synchronous_commit=on`, the default; PostgreSQL group-commits concurrent flushes). Earlier load numbers in this file were taken with `QUOTE_SYNC_COMMIT=off`; if p95 is tight on slow disks, set `QUOTE_SYNC_COMMIT=off` on the replicas (a crash may then lose quotes from the last fraction of a second; orders and claims are never lost) and say so.
* Replica clocks are trusted for the 30-day window and the calendar month (UTC).
* No authentication, rate limiting, taxes or multi-currency. The simulator rebuilds customer history from 32 days
  before the window, assuming the same orders would have been placed.
* The 200 quotes/s, p95 < 50 ms target: met with wide margin on the final build in the sandbox (p95 5.6-6.4 ms); on the shared 4-core Windows
  laptop used earlier it passed in the quieter runs and missed in the others (machine-wide stalls); see "What was verified".
  `docker compose up` itself was not run in the sandbox (no Docker): run `docker compose run --rm harness` once to confirm.

## With another week

1. (partly done) Exact search for dense bundles: the integer program in `engine/milp.py`. Still open: category-slot bundles
   with thousands of fills (3-6 categories) need a count-based model per category instead of enumerated patterns, and the
   capped (spend-threshold) searches stay on the bounded fallback.
2. Compile a new version in every worker as soon as it is published (LISTEN/NOTIFY), so the first quotes after a
   publish do not pay for the compile.
3. Pricing in a process pool (or a compiled core) so one heavy cart never delays others on the same worker.
4. (done) Per-unit refunds and threshold claw-back: `engine/returns.py`.
5. Quote retention and partitioning, metrics (latency, budget hits) and tracing.

## Layout

```
engine/    pure pricing: rules.py, index.py, candidates.py, search.py, milp.py, pricing.py, eligibility.py, spread.py, returns.py
app/       service.py (versions, quotes, redemption, returns, simulation), db.py, api.py (FastAPI),
           serve.py (starts the workers of one replica, one SO_REUSEPORT socket each)
tests/     unit, oracle, property, golden, service (SQLite + optional PostgreSQL) and API tests
harness/   datagen.py, golden_carts.json, run_golden.py, check_invariants.py, load_test.py,
           bench_engine.py, bench_dense.py, profile_engine.py (P3 calls no external services, so there is nothing to
           mock: the load generator plays the branches' tills and the app)
DESIGN.md  compose.yaml  Dockerfile  .github/workflows/ci.yml
```
