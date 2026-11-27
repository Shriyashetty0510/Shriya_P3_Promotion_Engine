# P3 Promotion & Pricing Engine

Run tests: `pip install -r requirements.txt && python -m pytest -q`

## Done so far
- Step 1 `engine.pricing.price_cart`: % / fixed / buy-X-get-Y, one promotion per unit,
  exact best-price search, deterministic tie-break, trace.
- Step 2 `engine.spread.spread_discount` / `refund_for_line`: exact-sum spread of an
  order-level discount (largest remainder, ties to last line), property-based tests.

- Step 3 exclusivity groups (`exclusive_group` on a rule): at most one rule per group per cart; losers traced as `exclusive_with <rule>`.

## Not done yet
API, versioning/replay, remaining rule types (bundle, spend threshold, Nth visit), once-per-30-days,
performance work, harness/, Docker, CI, design doc.
