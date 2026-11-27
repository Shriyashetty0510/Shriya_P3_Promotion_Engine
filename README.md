# P3 Promotion & Pricing Engine

Run tests: `pip install -r requirements.txt && python -m pytest -q`

## Done so far
- Step 1 `engine.pricing.price_cart`: % / fixed / buy-X-get-Y, one promotion per unit,
  exact best-price search, deterministic tie-break, trace.
- Step 2 `engine.spread.spread_discount` / `refund_for_line`: exact-sum spread of an
  order-level discount (largest remainder, ties to last line), property-based tests.

- Step 3 exclusivity groups (`exclusive_group` on a rule): at most one rule per group per cart; losers traced as `exclusive_with <rule>`.

- Step 4 `bundle_price` (N units for a fixed price, saving spread exactly over its units) and
  `spend_threshold` (order-level, fixed `amount` or `percent`, eligible on the value AFTER item
  promotions). The order-level discount is spread across lines by post-promotion value; the result
  has `line_discounts` summing exactly to `discount`. New trace reason: `threshold_not_met`.

## Assumptions (mention in design doc)
- Spend threshold is checked on the post-item-promotion total; one order-level rule per cart.
- Order-level discount is spread proportional to each line's post-promotion value.
- A bundle takes the most expensive free units of each sku first (largest saving).
- Refund for a line = line price - its discount share.

## Not done yet
API, versioning/replay, remaining rule types (Nth visit), once-per-30-days,
performance work, harness/, Docker, CI, design doc.
