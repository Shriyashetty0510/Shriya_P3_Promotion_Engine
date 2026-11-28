# P3: Promotion & Pricing Engine with best-price stacking: Design

Stack: Python 3.13, FastAPI, PostgreSQL 16, Docker Compose (2 stateless replicas). Code map: `engine/` = pure pricing, `app/` = service + HTTP, `harness/` = golden, invariant and load checks. Run/test/limits detail: [README.md](README.md). A 2-page PDF version of this document: [DESIGN.pdf](DESIGN.pdf).

## 1. Assumptions
* **Scale and input limits.** 50 branches, any till may call any replica; target 200 quotes/s with p95 < 50 ms. Carts ≤ 100 lines / 500 units, rule sets ≤ 5,000 rules; anything larger is rejected with 400.
* **Money** is integer minor units, one currency, no tax. Marketing publishes rules as JSON (*percent_off, fixed_off, buy_x_get_y, bundle_price, spend_threshold*; customer conditions *once_per_30_days, nth_visit* on any rule); they are validated once at publish and stored in canonical form.
* **Goal** = the lowest valid total. **Stacking policy:** a unit carries at most one non-stackable item promotion; stackable percent/fixed rules apply on top, compounding in priority order. Order level: at most one non-stackable rule (best total wins) plus any number of stackable *spend_threshold* rules (one per exclusive group), each tested on the value left after item promotions.
* **Determinism.** Ties go to more uses of higher-priority rules (priority desc, id asc), then a fixed canonical order. Percent rounds down per unit; buy-X-get-Y discounts the cheapest *get* units; discounts are spread over lines by largest remainder.
* **Customers.** Nth visit = Nth order reserved in the current UTC month (pending ones count, so two concurrent orders cannot both be “the 3rd”). Once-per-30-days = no live claim of that rule in 30 days. A quote with no customer cannot use customer-limited offers.
* **Time and state.** Replica clocks are assumed synchronised and trusted. A reservation lasts 300 s; a quote can be redeemed for 900 s. **A quote is advisory; redeem is authoritative**: the price at redeem can differ if eligibility changed meanwhile.

## 2. Component diagram
![Component diagram](docs/diagrams/component.png)

<details><summary>Text version of the component diagram</summary>

```text
 Clients: branch tills/app, marketing (publish, simulate), harness
        |                         |  (either replica; tills pick one)
        v                         v
 +--------------------- api1 :8001 ----------------------+     +-- api2 :8002 --+
 | app/serve.py   N workers, one SO_REUSEPORT socket each |     |  identical,    |
 |      v                                                 |     |  stateless     |
 | app/api.py     FastAPI, maps errors to 400/404/409/503 |     +-------+--------+
 |      v                                                 |             |
 | app/service.py PromoService: publish, quote, replay,   |             |
 |                redeem, returns, simulate               |             |
 |                cache: version -> compiled RuleIndex    |             |
 |      v                                                 |             |
 | engine/ (pure: no I/O, no clock, no randomness)        |             |
 |   rules.py, index.py ........ validate, compile/version|             |
 |   candidates.py, search.py, milp.py ... best packing   |             |
 |   pricing.py, spread.py ..... order rules, trace, split|             |
 |   eligibility.py, returns.py . once/30d, nth visit, refunds           |
 +----------------------------+---------------------------+             |
                              | SQL (transaction pool + autocommit      |
                              v  quote pool)                            v
                 +---------------------------------------------------------+
                 | PostgreSQL 16: rule_versions, active_version, quotes,   |
                 |                orders, returned_units                   |
                 +---------------------------------------------------------+
```

</details>

**Why it is shaped this way**
* **Replicas hold no state** except a cache of compiled rule versions (immutable, so never stale). PostgreSQL is the only source of truth; adding replicas needs no coordination.
* **The engine is pure** (no I/O, no clock, no randomness), so a stored quote replays to the identical result on any replica, at any later date.
* **Pricing never touches the database.** Per version the engine compiles a sku/category index that picks the ~40 of 500 rules able to affect a cart.
* **Best price = weighted set packing** (NP-hard), so greedy is wrong (8 of 40 golden carts). Identical units are counted as classes; independent parts are split; each part is solved by a memoised search with branch-and-bound, or by an integer program (HiGHS) when dense. Spend thresholds are checked after item promotions, so the engine also trades an item discount for a bigger order discount.
* **Bounded work:** a deterministic work budget (counted units, not time) keeps latency flat; past it the result is flagged *optimal: false*.
* **serve.py** gives each worker its own SO_REUSEPORT socket so keep-alive tills spread evenly across workers.

## 3. Data model
![Data model](docs/diagrams/datamodel.png)

```text
 active_version (id=1 CHECK, version) ..points to..> rule_versions (version PK, rules JSON, published_at)
                                                         ^ many
 quotes (id PK, version, customer, cart, blocked, result, created_at)  [insert-only]
      ^ 1                ^ 1 (priced at redeem)
      | orders.quote_id UNIQUE        | orders.priced_quote_id
 orders (id PK, quote_id, priced_quote_id, customer, status, reserved_at, expires_at,
         confirmed_at, claims)   INDEX (customer, reserved_at)
      ^ many
      | returned_units.order_id
 returned_units (order_id, unit) PK, refund
```

* **Immutable by design:** *rule_versions* and *quotes* are only ever inserted. *quotes.blocked* stores the eligibility decision used, so a replay needs no customer history. *orders.quote_id UNIQUE* makes redeem idempotent; *priced_quote_id* is the quote re-priced at redeem under the customer lock.
* JSON is stored as canonical text (sorted keys). Quote JSON uses lz4 TOAST compression when PostgreSQL offers it. The old *returns* table is created for compatibility but no longer written; refunds live in *returned_units*.

## 4. How data is kept consistent
![Quote and redeem flows](docs/diagrams/flows.png)

```text
QUOTE (claims nothing, one DB round trip)
  v = last active version seen -> read customer history (advisory) -> price_cart() (pure)
    -> INSERT quote ... WHERE active_version = v
         rows written = 1 -> return quote_id + result
         rows written = 0 -> a publish landed: reread pointer, reprice (3 tries, then 409)

REDEEM (authoritative, serialised per customer)
  BEGIN; advisory lock 'customer:<id>'
    -> order for this quote exists? yes -> return the same order (idempotent)
    -> no: quote older than 900 s? -> 409
    -> re-read customer's live orders; reprice with the quote's own version
    -> INSERT priced quote + INSERT order 'reserved' (expires_at = now + 300 s)
    -> COMMIT (lock released)
```

1. **Atomic publish.** One transaction (serialised by an advisory lock) inserts the next immutable version and moves the single *active_version* row. No replica can see a half-published rule set.
2. **A quote never mixes versions.** The worker prices in memory with the version it last saw, then records the quote with a **guarded insert** (*INSERT … WHERE active_version = v*). If a publish landed in between, 0 rows are written and the worker rereads and reprices. The insert is the quote’s linearization point, so every quote started after a publish returns uses the new version on every replica, in one DB round trip.
3. **Once per 30 days / Nth visit across replicas.** Quotes claim nothing (their history read is advisory). Redeem takes `pg_advisory_xact_lock('customer:<id>')`, re-reads that customer’s live orders, reprices with the quote’s own version and reserves the order and its claims in the same transaction. Of N concurrent redeems exactly one wins; the others are priced without the offer and the trace says why. A hash collision only adds waiting.
4. **Abandoned orders give the offer back with no job.** “Live” is computed, not stored: confirmed, or reserved and not yet expired. Confirm and cancel take the same lock as redeem, so they cannot race it.
5. **Exact replay.** same version + stored eligibility + deterministic engine → identical result, reported as *matches*; results also record the engine version.
6. **Money to the cent.** Largest-remainder spreading (1,000 over 3 lines = 333/333/334), so line discounts always sum to the discount. A return refunds what the unit actually paid (item discount + its share of order-level discounts); refunds are cumulative under a per-order lock, a unit cannot be returned twice (PK), and if the units that stay no longer reach a spend threshold the order used, that discount is clawed back whole. Total refunds never exceed what was paid.

## 5. What can fail and how it is handled
| Failure | Handling |
|---|---|
| Replica or worker dies | Stateless. If a worker dies the replica process exits non-zero and Docker restarts it (*restart: on-failure*); rules are recompiled on demand (one thread compiles, others wait); redeem is idempotent, so tills can retry. |
| Publish during pricing | Guarded insert writes nothing; the worker reprices with the new version (3 tries, then 409 “try again”). Two simultaneous publishes are serialised by an advisory lock. |
| Invalid rules, cart or oversize input | Rejected with 400 before any write; the active version is unchanged. |
| Database down or pool exhausted | 503, fail closed: a quote is only returned once it is recorded against the active version, so nothing is ever priced from a possibly stale version. |
| Database crash right after a quote | Quotes are durable by default (*synchronous_commit=on*). With *QUOTE_SYNC_COMMIT=off* the last fraction of a second of quotes can be lost: redeem returns 404 and the till re-quotes. Orders and claims always use full transactions. |
| Two branches redeem for one customer | Advisory lock serialises them: one claim, the other order is full price with a reason (verified: 200 concurrent redeems → exactly 1 winner). |
| Till retries or times out on redeem | *orders.quote_id UNIQUE* plus an existence check returns the same order; no double claim. |
| Order abandoned / confirm after expiry | Reservation expires after 300 s and stops counting; confirming an expired order returns 409; cancel releases the claim. |
| Pathological or dense cart | Deterministic work budget, fallback search, integer program for dense components; result is exact-sum and replayable, flagged *optimal: false* if not proven best. |
| Engine code changes after a quote | Replay reports *matches: false* and the stored result carries the engine version, so a price change is detectable, never silent. |
| Over-refund or double return | Refund = max(0, entitled − already refunded) under a per-order lock; (order, unit) primary key blocks a repeat. |

## 6. What was left out on purpose
* **Authentication, rate limiting, tax, multi-currency**: outside the pricing problem; left to the deployment environment.
* **Stackable bundles and buy-X-get-Y** (stackable *item* rules are per-unit percent/fixed only): they would make the packing non-separable; documented as unsupported.
* **Push-based version activation** (LISTEN/NOTIFY): a pointer read per quote is simpler and linearizable; cost is that the first quote after a publish pays one rule compile.
* **Proven optimum on very dense rule sets** (500 rules on 3–6 categories): bounded and flagged *optimal: false* (measured about 1% above the best total on average, worst cases a few percent) instead of risking the latency target.
* **Quote retention/partitioning, metrics, tracing, a load balancer** (two replica ports are exposed; tills pick one), and **clock-skew tolerance** (replica clocks are trusted).
