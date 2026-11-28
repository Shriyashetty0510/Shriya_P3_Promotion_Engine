"""Exact packing of a dense component with an integer program (optional accelerator).

The pure-Python search in engine/search.py is exact on ordinary carts but gives up on dense ones
(hundreds of patterns on a few categories: its optimistic bound is loose, and the state space
explodes). The same packing problem is a small integer program whose LP relaxation is tight, so
HiGHS (through scipy.optimize.milp) proves the optimum of those components in milliseconds.

  maximise   sum gain_p * x_p
  subject to sum_p use[p][c] * x_p <= units of class c        (each unit in at most one pattern)
             one rule per exclusive group that matters         (binary owner y_rule, x_p <= M_p * y_rule)
             sum_p gain_p * x_p <= cap                         (only for the capped searches)
             x_p integer >= 0

Determinism: the model is built in canonical pattern order, HiGHS runs single-threaded with
mip_rel_gap = 0 and a node limit (counted work, never a clock), so the same cart gives the same
selection on every replica and replay. The objective carries a small tie-break term (more uses of
higher-priority rules) scaled below one minor unit of saving, so the total is exactly optimal and
equal totals go to the better-priority combination.

scipy is optional: without it, `available()` is False and the search keeps its bounded fallback.
Set PROMO_MILP=off to disable it.
"""
import os

try:                                     # optional dependency
    import numpy as np
    from scipy.optimize import Bounds, LinearConstraint, milp
    from scipy.sparse import coo_matrix
except Exception:                        # pragma: no cover - exercised only when scipy is missing
    np = None

NODE_LIMIT = 5_000          # branch-and-bound nodes: a deterministic cap (HiGHS counts nodes, not time)
MAX_PATTERNS = 4_000        # larger models are left to the bounded fallback
TIE = True
LINK = "rule"
PRESOLVE = True
ENABLED = os.environ.get("PROMO_MILP", "on").lower() != "off"


def available():
    return ENABLED and np is not None


def solve(room, patterns, rank, group_of, cap=None):
    """Best multiset of `patterns` as ({pattern: times}, proven_optimal), or None if the model is
    too large, the solver is unavailable or it found nothing valid. `room[c]` = units of class c,
    `rank` the canonical pattern order, `group_of[p]` the exclusive group that matters (or None)."""
    if not available() or not patterns or len(patterns) > MAX_PATTERNS:
        return None
    pats = sorted(patterns, key=rank.get)
    if cap is None:                 # dominance only holds without a cap: under a cap the smaller saving may be the one that fits
        pats = _prune(pats, rank, group_of)
    n = len(pats)
    cls = sorted({c for p in pats for c, _ in p.use})
    crow = {c: i for i, c in enumerate(cls)}
    owners = sorted({(group_of[p], p.rule_pos) for p in pats if group_of[p] is not None})
    ycol = {o: n + i for i, o in enumerate(owners)}
    groups = sorted({g for g, _ in owners})
    nvar = n + len(owners)

    times = [min(room[c] // k for c, k in p.use) for p in pats]          # most applications of each pattern
    rows, cols, vals, lo, hi = [], [], [], [], []

    def row(entries, low, high):
        r = len(lo)
        for col, val in entries:
            rows.append(r)
            cols.append(col)
            vals.append(val)
        lo.append(low)
        hi.append(high)

    per_class = {c: [] for c in cls}
    for i, p in enumerate(pats):
        for c, k in p.use:
            per_class[c].append((i, k))
    for c in cls:
        row(per_class[c], 0, room[c])
    for g in groups:
        row([(ycol[o], 1) for o in owners if o[0] == g], 0, 1)
    if LINK == "pattern":
        for i, p in enumerate(pats):
            if group_of[p] is not None:
                row([(i, 1), (ycol[(group_of[p], p.rule_pos)], -max(times[i], 1))], -np.inf, 0)
    else:
        members = {}
        for i, p in enumerate(pats):
            if group_of[p] is not None:
                members.setdefault((group_of[p], p.rule_pos), []).append(i)
        for o, idxs in members.items():
            row([(i, 1) for i in idxs] + [(ycol[o], -max(sum(times[i] for i in idxs), 1))], -np.inf, 0)
    if cap is not None:
        row([(i, p.gain) for i, p in enumerate(pats)], 0, cap)

    positions = sorted({p.rule_pos for p in pats})
    weight = {pos: len(positions) - i for i, pos in enumerate(positions)}   # earlier rule: larger weight
    units = sum(room[c] for c in cls)
    scale = units * len(positions) + 1                                      # tie-break total < 1 minor unit
    cost = np.zeros(nvar)
    for i, p in enumerate(pats):
        cost[i] = -(p.gain * scale + weight[p.rule_pos]) if TIE else -p.gain
    upper = np.array([float(t) for t in times] + [1.0] * len(owners))
    matrix = coo_matrix((vals, (rows, cols)), shape=(len(lo), nvar)).tocsr()
    result = milp(cost, constraints=LinearConstraint(matrix, np.array(lo, dtype=float), np.array(hi, dtype=float)),
                  integrality=np.ones(nvar), bounds=Bounds(np.zeros(nvar), upper),
                  options={"mip_rel_gap": 0.0, "node_limit": NODE_LIMIT, "presolve": PRESOLVE})
    if result.x is None:
        return None
    counts = {}
    for i, p in enumerate(pats):
        k = int(round(result.x[i]))
        if k > 0:
            counts[p] = k
    if not _valid(room, counts, group_of, cap):
        return None
    return counts, result.status == 0


def _prune(pats, rank, group_of):
    """Drop patterns that can never be needed: B is dominated by A when both consume exactly the same
    units, A saves at least as much (ties: the earlier pattern), and A either has no exclusive group
    that matters or is the same rule as B, so swapping B for A in any selection stays valid and is
    never worse. The optimum is unchanged; the model is several times smaller on dense carts."""
    best = {}                                  # use -> [(gain, rank, pattern)] of the free (ungrouped) kept ones
    free = {}
    for p in sorted(pats, key=lambda p: (-p.gain, rank[p])):
        if group_of[p] is None:
            free.setdefault(p.use, p)          # first = highest gain, earliest
    out = []
    for p in pats:
        top = free.get(p.use)
        if top is not None and top is not p and (top.gain, -rank[top]) >= (p.gain, -rank[p]):
            continue                           # an ungrouped pattern on the same units is at least as good
        if top is None and group_of[p] is not None:
            same = best.get((p.use, p.rule_pos))
            if same is not None and same.gain >= p.gain:
                continue                       # same rule, same units, saves no more
            best[(p.use, p.rule_pos)] = p
        out.append(p)
    return out


def _valid(room, counts, group_of, cap):
    """Re-check the solver's answer in exact integer arithmetic."""
    left, owner, saving = list(room), {}, 0
    for p, k in counts.items():
        for c, u in p.use:
            left[c] -= u * k
            if left[c] < 0:
                return False
        g = group_of[p]
        if g is not None and owner.setdefault(g, p.rule_pos) != p.rule_pos:
            return False
        saving += p.gain * k
    return cap is None or saving <= cap
