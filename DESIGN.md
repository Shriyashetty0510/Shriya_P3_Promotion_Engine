# P3 Promotion and pricing engine — design

## 1. The hard core
1. **Best price is a packing problem, not a sort.** A unit carries one non-stackable promotion, so choosing promotions is weighted set packing (NP-hard). Biggest-saving-first is wrong on 8 of the 40 golden carts.
2. **Spend thresholds couple everything.** They are checked *after* item promotions, so the cheapest total sometimes gives up an item discount to keep a bigger order discount.
3. **Versions switch atomically; quotes replay exactly**, months later, on any replica.
4. **Once-per-30-days holds across replicas**, even for two branches in the same second, and an abandoned order gives the offer back.
5. **Money adds up to the cent**, across lines and partial returns.

## 2. Assumptions and policy
* Integer minor units; cart lines are `{sku, category, unit price, qty}`. Rules are validated at publish and stored in canonical form.
* One **non-stackable item promotion** per unit (percent/fixed on item or category, buy-X-get-Y, bundle). **Stackable** rules (percent/fixed, no group) always apply on top, compounding in priority order. Order-level promotions apply to the value after item promotions: at most **one non-stackable** one (the best total wins) plus any number of **stackable** ones (`spend_threshold` with `stackable: true`; one per exclusive group). Each threshold is tested on that value, and each rule takes its percent/amount from what the earlier ones left, in canonical order. Each is spread over the lines separately, exactly.
* Buy-X-get-Y: the cheapest *get* units of each group are discounted; the engine picks the grouping. When units of equal price compete for the discounted slot, every choice is generated as its own pattern, so a stackable rule on one of them can make that one the better recipient. Bundle savings are spread over its units by price. Percent rounds down per unit.
* **Ties**: more uses of higher-priority rules win, rule by rule (priority desc, id asc); then a fixed canonical order.
* **Nth visit** = Nth order placed this UTC month (pending ones count). **Once per 30 days** = since the last redemption. Both are conditions usable on any rule.

## 3. Components
```
 tills / app ─► api1 ─┐ (4 workers each,            ┌───────── PostgreSQL ─────────┐
 harness     ─► api2 ─┤  stateless)                  │ rule_versions (append-only)  │
                      └───────── SQL ──────────────► │ active_version (one pointer) │
 app/serve.py    4 workers, one SO_REUSEPORT socket  │ quotes (immutable)           │
 app/service.py  versions, quotes, redemption        │ orders, returns              │
 app/api.py      HTTP + status codes; app/db.py      └──────────────────────────────┘
     │ calls (pure: no I/O, no clock)
 engine/ rules.py validate → index.py compile per version (cached per process)
         → candidates.py unit classes + patterns → search.py exact search
         → pricing.py order rules, trace, exact spread │ eligibility.py │ spread.py
```

## 4. How pricing stays exact and fast
1. **Compiled index per version**: sku/category inverted index + quantity check select the ~40 of 500 rules that can touch a cart. Pricing never touches the database.
2. **Unit classes**: identical units are counted, not enumerated. **Patterns**: every way to apply a rule once; stackable effects are folded into pattern gains.
3. **Components**: patterns sharing no class and no exclusive group that actually has two rules in the cart are solved independently.
4. **Memoised DP + branch and bound**: branch on one unit of the first class with units left; memoise on (units left, owners of still-usable groups); decide single-discount classes in one step; try moves best-first and stop when an optimistic bound (price minus an equal share of what a group still pays, per unit) cannot tie.
5. **Thresholds**: the best item saving *under a cap* (subtotal − min_spend) comes from reachable-savings bitsets shared by all caps; options whose upper bound cannot beat the best known total are skipped.
6. **Budget**: a deterministic work budget (moves examined, not time, so replays match). Past it, the component is re-solved on a thinned pattern set and greedily, the better result is kept and the trace says `"optimal": false`.

Measured, engine only, 500 rules spread over 40 categories, 30-line carts, all different: p50 ≈ 3 ms, p95 ≈ 6 ms; 1,500/1,500 carts proven optimal; slowest ≈ 5 ms in 4,000 carts after the budget fix below. A dense meal-deal cart (10 items in each of 3 groups) hits the budget and returns in ≈ 25 ms (the exact search needs minutes); where checkable, the fallback found the optimum.

**Dense rule sets (integer program).** A component with more than 120 patterns goes to `engine/milp.py`: the same packing problem as a small integer program solved by HiGHS (scipy), deterministic (single thread, zero MIP gap, node limit), proven optimal for 20 and 10 categories, where the DP used to overcharge by about 2-4% on average. Without scipy, or with `PROMO_MILP=off`, the bounded search below applies unchanged.

**Where the bounded search still applies:** the figures above need rules spread over many categories. With the same 500 rules packed onto 3-20 categories (`harness/bench_dense.py`), most rules are relevant to every cart and the carts are flagged `optimal: false`. Both the search (a budget that follows the cart: 16,000 work units when its largest component has at most 120 patterns, so every normal cart finishes exactly, else 5,000; 1,500 per fallback and 3,000 for all fallbacks of one cart; a unit also charges for the state size, so the budget tracks latency; a component with more than 250 patterns, which the exact search never finished in measurement, skips straight to the fallback so the doomed attempt does not burn the budget) and pattern generation (300 candidates per rule, 800 per cart, counted as work done so replays match) are bounded. The 800 are spent **best-first**: bundle and buy-X-get-Y rules are ranked by `rule_bound`, a cheap upper estimate of one application's saving on this cart (top-priced matching units; it only ranks, never prices), ties by rule position, so a low-value rule early in priority order cannot starve a valuable one; this is the same idea as capping the promotions evaluated per group in commercial engines, but ranked by value instead of by order. When a rule still hits its cap, its fills are re-enumerated most-expensive-class first. p50 is 11 / 19 / 25 / 24 ms at 20 / 10 / 6 / 3 categories, p95 21 / 31 / 37 / 32 ms, p99 26 / 42 / 42 / 37 ms (400 carts per setting, warm; before the budget was sized by latency, p99 at 20 categories was 135 ms). Against a high-budget reference the average total is +0.6% / +0.0% / +0.9% / +0.6%, worst single cart up to +11% (README: +4.3% in the last re-measurement; `harness/gap_check.py` now reproduces the comparison: at 20 categories mean +0.81%, worst +4.08% over 20 carts; at 10 / 6 / 3 categories no cart above the reference, which cannot prove optimality there either, so these are lower bounds; the +11% was a single earlier observation). The result stays deterministic and exact-sum but is not proven optimal, and p95 at every density tested is under half the 50 ms target (not guaranteed on slower hardware).

## 5. Data model
`rule_versions(version, rules, published_at)` immutable · `active_version(id = 1, version)` the pointer · `quotes(id, version, customer, cart, blocked, result, created_at)` immutable; `blocked` is the eligibility decision used, so replay needs no history · `orders(id, quote_id UNIQUE, priced_quote_id, customer, status, reserved_at, expires_at, confirmed_at, claims)`, indexed on `(customer, reserved_at)` · `returned_units(order_id, unit, refund)` (the legacy `returns` table is no longer written).

## 6. Consistency model
* **Publish**: one transaction inserts the version and moves the pointer.
* **Quote** claims nothing. A worker prices with the immutable version it last saw active and records the quote with a *guarded insert* (`INSERT … SELECT … WHERE active version = the one used`): if a publish happened meanwhile, nothing is written and the worker rereads and reprices. The insert is the quote's linearization point, so no quote mixes versions and every quote started after a publish returns uses the new version on every replica, in one database round trip. Quotes are appended with `synchronous_commit=on` by default, so every issued quote survives a database crash (audit trail); `QUOTE_SYNC_COMMIT=off` is the faster, less durable option (a crash may then lose a just-issued quote, never an order or claim); customer history read at quote time is advisory.
* **Redeem**: per-customer `pg_advisory_xact_lock`; re-read history, reprice with the quote's version, reserve the order and claims for 300 s. One of N concurrent redemptions wins; losers are priced without the offer and told why. `orders.quote_id UNIQUE` makes it idempotent.
* **Abandoned orders**: an expired reservation stops counting in the eligibility function — no job, no API call. Confirm keeps the claim; cancel releases it.
* **Replay**: same version + stored eligibility + deterministic engine (integers, canonical order, no clock) → identical result, reported as `matches`.
* **Money**: largest-remainder spread, ties to the last line (1,000 over three lines → 333/333/334). A return refunds the units' actual net price (`engine/returns.py`: item savings per unit, each order-level rule's line share spread over the line's units, exact). Refunds are cumulative: total refunded = paid − cost of the units that stay. If the remaining units fall below a spend threshold the order used, that rule's whole discount is clawed back, so a fully returned order refunds exactly what was paid and no sequence of returns can refund more.

## 7. Failure modes
| Failure | Handling |
|---|---|
| Replica dies or restarts | Stateless; rules recompiled on demand (one thread per version); a dead worker restarts its container; clients retry; redeem is idempotent. |
| Publish while a quote is being priced | The guarded insert writes nothing; the worker reprices with the new version. |
| Database down | Fail closed with 503 — never price from a possibly stale version. |
| Database crash just after a quote | That quote may be lost; redeeming it fails and the till re-quotes. |
| Two branches redeem for one customer | Advisory lock serialises them: one claim, one full-price order with a reason. |
| Lock-key hash collision | Extra waiting only, never a double claim. |
| Order abandoned | Reservation expires after 300 s; the offer is available again. |
| Invalid rule set | Rejected before the transaction; active version unchanged. |
| Pathological cart | Work budget and fallback; `optimal: false`, still exact-sum and deterministic. |
| Engine code changes | Results record `engine`; a replay that differs shows `matches: false`. |

## 8. Deliberately left out
Authentication, rate limits, taxes, currencies; stackable bundles/buy-X-get-Y; push-based version activation (a pointer read per quote is simpler and linearizable); quote retention; a load balancer. **Remaining risk**: rule sets concentrated on few categories (and dense category bundles over many distinct items) are exponential for the exact search and costly in pattern generation — both are bounded and ranked best-first and flagged `optimal: false`, at a small cost in price quality, and p95 is 21-24 ms there, under the 50 ms target (see section 4).
