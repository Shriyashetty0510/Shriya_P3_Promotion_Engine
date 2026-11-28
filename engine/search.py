"""Exact best-price search: choose a multiset of patterns, each cart unit in at most one.

This is weighted set packing (NP-hard in general), which is why greedy is wrong on
adversarial carts. The search is exact and stays fast because:

 1. Only rules the index found relevant produce patterns (engine/index.py).
 2. Identical units are compressed into classes (engine/candidates.py).
 3. An exclusive group only matters when two different rules of it can apply to
    this cart; otherwise it is ignored here.
 4. Patterns that share no class and no (mattering) group are independent, so the
    problem splits into components, each solved on its own.
 5. Inside a component, classes are ordered so that interacting classes sit next to
    each other (Cuthill-McKee), and a memoised DP branches on one unit of the first
    class that still has units (the "pivot"): either a pattern containing that class
    takes it, or it is left without a promotion. Each selection is built in one
    canonical order and each sub-problem is solved once. A sub-problem is (remaining
    units, owners of the groups that can still be used): an owner is forgotten as
    soon as no pattern of its group can still apply, which keeps the state small.
 6. A class whose only patterns are single-unit discounts is decided in one step
    (every unit of it gets the same rule: mixing could only lose saving).
 7. Branch and bound inside each sub-problem: moves are tried best-first by an
    optimistic bound (each remaining unit's best credit, see Pattern.shares), and
    the loop stops at the first move whose bound cannot even tie the best found.
 8. A deterministic work budget per cart (moves examined, not milliseconds, so a
    replay takes the same path) caps the effort. A component that runs past it is
    solved again over a thinned pattern set, else greedily, and the result is
    flagged optimal=False. Other components stay exact.

Two evaluators share the move structure:
  best()            maximise (saving, tie-break vector): the normal case.
  savings_under()   for each cap, the largest saving <= cap. Reachable savings are
                    kept as a bitset (bit s set = saving s reachable), computed once
                    for the largest cap and reused for the others; selection_under()
                    rebuilds a selection only for the option that wins. Used when
                    spend thresholds need item savings kept under a cap.

Ties: equal saving -> the better tie-break vector (application counts per rule,
compared rule by rule in canonical order: more uses of a higher-priority rule win);
still equal -> the move that comes first in canonical pattern order.
"""
from collections import deque
from dataclasses import dataclass, replace
from math import lcm
from operator import mul

from . import milp

DEFAULT_BUDGET = 5_000      # work units per cart when its search problem is large (dense cart); see Budget
NORMAL_BUDGET = 16_000      # work units when every component is small: the exact search is cheap there, but a few
                            # carts of the generated workload need ~7,000 and rare ones more. Sized by LATENCY, not by
                            # optimism: a unit costs 2.6-4.5 us in CPython, so the old 40,000 let one dense cart run
                            # 100+ ms (p99 ~ 97 ms on 20 categories); 16,000 keeps the worst cart under ~45 ms
NORMAL_MAX_COMPONENT = 120  # patterns in the largest component up to which a cart counts as "normal"
                            # (generated workload: max 94 in 4,000 carts; dense carts that cannot finish start at ~100)
FALLBACK_BUDGET = 1_500     # work units for each thinned re-solve
FALLBACK_POOL = 3_000       # ... and for all of them together: a cart with many overrunning components cannot stack
                            # fallback after fallback past the latency target (deterministic, like the budget)
EQUAL_SHARES = lcm(*range(1, 61))   # every pattern uses at most 60 units: gain per unit compares as an int
EXACT_MAX_PATTERNS = 250     # a component with more patterns goes straight to the fallback: the exact search never
                             # finished on one (largest solved: 142; hopeless dense ones start at ~330), so the
                             # attempt only burned the budget before the same fallback ran
CAPPED_MILP = False         # use the integer program for the capped (spend-threshold) searches too: slower, see engine/milp.py
FALLBACK_KEEP = 3           # multi-unit patterns kept per class by the thinned re-solve


class BudgetExceeded(Exception):
    pass


class Budget:
    """Work allowance shared by every search made for one cart.

    Budget() sizes itself from the first Search built with it: a cart whose largest component is small gets
    NORMAL_BUDGET (it will finish exactly), a dense one DEFAULT_BUDGET (it cannot finish anyway, and its
    fallback must run inside the latency target). The size depends only on the cart's patterns, so a replay
    takes the same path. Budget(n) is a fixed allowance (tests, benchmarks)."""

    def __init__(self, work=None):
        self.auto = work is None
        self.left = DEFAULT_BUDGET if work is None else work
        self.fallback_left = FALLBACK_POOL      # work the thinned re-solves of this cart may spend in total

    def size_for(self, largest_component):
        if self.auto:
            self.auto = False
            self.left = NORMAL_BUDGET if largest_component <= NORMAL_MAX_COMPONENT else DEFAULT_BUDGET

    def spend(self, work):
        self.left -= work
        if self.left < 0:
            raise BudgetExceeded


@dataclass(frozen=True)
class Selection:
    saving: int
    vector: tuple         # tie-break vector
    applications: tuple   # ((pattern, times applied), ...) in canonical order
    optimal: bool

    def uses_group(self, group):
        return any(p.group == group for p, _ in self.applications)


def add_count(vector, pos, n):
    """Tie-break vector plus n applications of the rule at position `pos` (kept sorted)."""
    for i, (p, c) in enumerate(vector):
        if p == pos:
            return vector[:i] + ((p, c + n),) + vector[i + 1:]
        if p > pos:
            return vector[:i] + ((pos, n),) + vector[i:]
    return vector + ((pos, n),)


def better(v, w):
    """True if tie-break vector v beats w: compared rule by rule in canonical order,
    the first rule applied a different number of times decides; more wins."""
    for (p, c), (q, d) in zip(v, w):
        if p != q:
            return p < q          # v applies a higher-priority rule that w does not
        if c != d:
            return c > d
    return len(v) > len(w)


def _take(rem, use, n):
    """Remaining units after n applications using `use`, or None if they do not fit."""
    new = list(rem)
    for i, k in use:
        new[i] -= k * n
        if new[i] < 0:
            return None
    return tuple(new)


def _own(owners, group, rule_pos):
    """One rule per exclusive group. owners = ((group, rule position), ...), sorted.
    Returns the owners after using `rule_pos`, or None if its group is taken."""
    if group is None:
        return owners
    for g, pos in owners:
        if g == group:
            return owners if pos == rule_pos else None
    return tuple(sorted(owners + ((group, rule_pos),)))


def _pivot(rem, start=0):
    """First class with units left. The pivot never moves backwards, so callers pass the old one."""
    for i in range(start, len(rem)):
        if rem[i]:
            return i
    return None


def _interaction_order(class_ids, patterns, group_of):
    """Breadth-first from a least-connected class (Cuthill-McKee): classes that share a
    pattern or a group end up close, so the DP closes groups early."""
    links = {c: set() for c in class_ids}
    members = {}
    for p in patterns:
        used = [c for c, _ in p.use]
        for c in used:
            links[c].update(used)
        if group_of[p] is not None:
            members.setdefault(group_of[p], set()).update(used)
    for used in members.values():
        for c in used:
            links[c].update(used)
    order, seen = [], set()
    for start in sorted(class_ids, key=lambda c: (len(links[c]), c)):
        if start in seen:
            continue
        seen.add(start)
        queue = deque([start])
        while queue:
            c = queue.popleft()
            order.append(c)
            for n in sorted(links[c] - seen, key=lambda x: (len(links[x]), x)):
                seen.add(n)
                queue.append(n)
    return order


class _Component:
    """Classes and patterns that interact, with classes in local (search) order."""

    def __init__(self, class_ids, room, patterns, group_of):
        self.patterns = patterns
        if len(class_ids) == 1:                  # the common case, built without the general machinery
            self._single(class_ids[0], room, patterns, group_of)
            return
        order = _interaction_order(class_ids, patterns, group_of)
        local = {c: i for i, c in enumerate(order)}
        self.caps = tuple(room[c] for c in order)
        self.bound = [0] * len(order)            # best credit one unit of each class can earn
        for p in patterns:
            for c, credit in p.shares:
                self.bound[local[c]] = max(self.bound[local[c]], credit)
        self.moves = [[] for _ in order]         # pivot -> [(pattern, local use, group, bound used)]
        for p in patterns:
            use = tuple(sorted((local[c], k) for c, k in p.use))
            spent = sum(k * self.bound[i] for i, k in use)
            self.moves[use[0][0]].append((p, use, group_of[p], spent))
        self.bulk = [all(len(u) == 1 and u[0][1] == 1 for _, u, _, _ in m) for m in self.moves]
        # open[k]: groups that still have a pattern once the pivot has reached class k
        self.open = [frozenset()] * (len(order) + 1)
        for k in range(len(order) - 1, -1, -1):
            self.open[k] = self.open[k + 1] | {g for _, _, g, _ in self.moves[k] if g is not None}

    def _single(self, c, room, patterns, group_of):
        self.caps = (room[c],)
        self.bound = [max(credit for p in patterns for _, credit in p.shares)]
        self.moves = [[(p, ((0, p.use[0][1]),), group_of[p], p.use[0][1] * self.bound[0]) for p in patterns]]
        self.bulk = [all(p.units == 1 for p in patterns)]
        self.open = [frozenset(group_of[p] for p in patterns) - {None}, frozenset()]


class Search:
    def __init__(self, classes, patterns, budget=None, thin_on_overrun=True):
        self.classes = classes
        self.patterns = list(patterns)
        self.rank = {p: i for i, p in enumerate(self.patterns)}   # canonical pattern order
        self.room = [len(c.unit_ids) for c in classes]
        self.budget = budget or Budget()
        self.thin_on_overrun = thin_on_overrun
        rules_of = {}
        for p in self.patterns:
            if p.group is not None:
                rules_of.setdefault(p.group, set()).add(p.rule_pos)
        self.group_of = {p: p.group if p.group is not None and len(rules_of[p.group]) > 1 else None
                         for p in self.patterns}
        self.components = self._split()
        self.budget.size_for(max((len(c.patterns) for c in self.components), default=0))

    def _split(self):
        """Union-find: a pattern joins the classes it uses; a mattering group joins its patterns."""
        parent = list(range(len(self.room)))

        def find(x):
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        anchor = {}
        for p in self.patterns:
            first = p.use[0][0]
            for c, _ in p.use[1:]:
                parent[find(c)] = find(first)
            group = self.group_of[p]
            if group is not None:
                if group in anchor:
                    parent[find(first)] = find(anchor[group])
                else:
                    anchor[group] = first
        members = {}
        for p in self.patterns:
            members.setdefault(find(p.use[0][0]), []).append(p)
        comps = []
        for pats in sorted(members.values(), key=lambda ps: min(c for p in ps for c, _ in p.use)):
            class_ids = sorted({c for p in pats for c, _ in p.use})
            comps.append(_Component(class_ids, self.room, pats, self.group_of))
        return comps

    # ---------- shared helpers ----------

    def _state(self, ci, rem, owners, start=0):
        """Canonical sub-problem key (component, remaining units, owners, pivot class).
        Owners of groups that can no longer be used are dropped; pivot None = component done."""
        k = _pivot(rem, start)
        if k is None:
            return (ci, rem, (), None)
        if owners:
            open_groups = self.components[ci].open[k]
            owners = tuple(o for o in owners if o[0] in open_groups)
        return (ci, rem, owners, k)

    def _start(self, ci):
        return self._state(ci, self.components[ci].caps, ())

    def _ordered(self, counts):
        apps = tuple(sorted(counts.items(), key=lambda pc: self.rank[pc[0]]))
        vector = ()
        for p, n in apps:
            vector = add_count(vector, p.rule_pos, n)
        return apps, vector

    # ---------- exact optimum ----------

    def best(self):
        """The best selection: each component exact, or its flagged fallback past the budget."""
        self.solved = []                                   # per component: (saving, counts, optimal)
        for ci in range(len(self.components)):
            try:
                if len(self.components[ci].patterns) > EXACT_MAX_PATTERNS:
                    raise BudgetExceeded                    # decided by size alone: deterministic, no work spent
                found, part = self._solve_component(ci)
                self.solved.append((found, part, True))
            except BudgetExceeded:
                fallback = self._fallback(self.components[ci].patterns, None)
                self.solved.append((fallback.saving, dict(fallback.applications), fallback.optimal))
        return self._combine(self.solved)

    def best_excluding(self, group):
        """The best selection when no rule of `group` may be used (its order-level rule takes the
        group). Call after best(): only components containing the group are solved again."""
        parts = []
        for ci, comp in enumerate(self.components):
            if any(p.group == group for p in comp.patterns):
                kept = [p for p in comp.patterns if p.group != group]
                again = Search(self.classes, kept, self.budget, self.thin_on_overrun).best()
                parts.append((again.saving, dict(again.applications), again.optimal))
            else:
                parts.append(self.solved[ci])
        return self._combine(parts)

    def _combine(self, parts):
        counts, saving, optimal = {}, 0, True
        for found, part, ok in parts:
            saving += found
            optimal = optimal and ok
            for p, n in part.items():
                counts[p] = counts.get(p, 0) + n
        apps, vector = self._ordered(counts)
        return Selection(saving, vector, apps, optimal)

    def _solve_component(self, ci):
        comp = self.components[ci]
        if len(comp.patterns) > NORMAL_MAX_COMPONENT and milp.available():
            raise BudgetExceeded                            # dense: the integer program proves it faster than this DP
        if len(comp.caps) == 1 and comp.bulk[0]:
            # One class, single-unit discounts only: every unit takes the best rule
            # (equal savings: the higher-priority rule, as the tie-break vector would pick).
            pattern = min(comp.patterns, key=lambda p: (-p.gain, p.rule_pos))
            return pattern.gain * comp.caps[0], {pattern: comp.caps[0]}
        self.memo = {}
        root = self._start(ci)
        saving = self._best(root)[0]
        counts, state = {}, root
        while (move := self.memo[state][2]) is not None:     # follow the stored best moves
            pattern, n, state = move
            if pattern is not None:
                counts[pattern] = counts.get(pattern, 0) + n
        return saving, counts

    def _best(self, state):
        """(saving, tie-break vector, first move) of the best completion of this component."""
        if state in self.memo:
            return self.memo[state]
        ci, rem, owners, k = state
        comp = self.components[ci]
        if k is None:
            self.memo[state] = (0, (), None)
            return self.memo[state]
        self.budget.spend(len(comp.moves[k]) + 1 + (len(rem) >> 2))   # moves plus the per-state tuple work
        n = rem[k] if comp.bulk[k] else 1
        bound = sum(map(mul, rem, comp.bound))
        # Candidate moves with their optimistic value; leaving the pivot unpromoted ranks last.
        moves = [(bound - n * comp.bound[k], len(self.rank), None, rem[:k] + (rem[k] - n,) + rem[k + 1:], owners)]
        for pattern, use, group, spent in comp.moves[k]:
            new_rem, new_owners = _take(rem, use, n), _own(owners, group, pattern.rule_pos)
            if new_rem is not None and new_owners is not None:
                moves.append((pattern.gain * n + bound - n * spent, self.rank[pattern], pattern, new_rem, new_owners))
        moves.sort(key=lambda m: (-m[0], m[1]))

        best_s, best_v, best_rank, best_move = -1, (), None, None
        for optimistic, rank, pattern, new_rem, new_owners in moves:
            if optimistic < best_s:
                break                                   # sorted: nothing left can even tie
            nxt = self._state(ci, new_rem, new_owners, k)
            s, v, _ = self._best(nxt)
            if pattern is not None:
                s += pattern.gain * n
                v = add_count(v, pattern.rule_pos, n)
            if s > best_s or (s == best_s and (better(v, best_v) or (v == best_v and rank < best_rank))):
                best_s, best_v, best_rank, best_move = s, v, rank, (pattern, n, nxt)
        self.memo[state] = (best_s, best_v, best_move)
        return self.memo[state]

    # ---------- largest saving under caps ----------

    def savings_under(self, caps):
        """The largest saving <= each cap, exactly. Raises BudgetExceeded past the budget.
        Call selection_under(saving) afterwards for the option that is actually chosen."""
        if not self.components:
            return [0 for _ in caps]
        limit = NORMAL_MAX_COMPONENT if milp.available() and CAPPED_MILP else EXACT_MAX_PATTERNS
        if any(len(comp.patterns) > limit for comp in self.components):
            raise BudgetExceeded                            # too large to enumerate reachable savings: use the fallback
        self.reach_memo = {}
        self.cap = max(caps)
        self.mask = (1 << (self.cap + 1)) - 1
        self.root = self._start(0)
        reach = self._reach(self.root)
        return [(reach & ((1 << (cap + 1)) - 1)).bit_length() - 1 for cap in caps]   # bit 0 always set

    def selection_under(self, target):
        """A selection whose saving is exactly `target` (a value savings_under returned)."""
        if not self.components:
            return Selection(0, (), (), True)
        apps, vector = self._ordered(self._walk_to(self.root, target))
        return Selection(target, vector, apps, True)

    def fallback_under(self, cap):
        return self._fallback(self.patterns, cap)

    def _reach(self, state):
        """Bitset of the savings (<= the largest cap) reachable from `state` to the last component."""
        if state in self.reach_memo:
            return self.reach_memo[state]
        ci, rem, owners, k = state
        if k is None:
            bits = 1 if ci + 1 == len(self.components) else self._reach(self._start(ci + 1))
        else:
            comp = self.components[ci]
            self.budget.spend(len(comp.moves[k]) + 1)
            bits = self._reach(self._state(ci, rem[:k] + (rem[k] - 1,) + rem[k + 1:], owners, k))
            for pattern, use, group, _ in comp.moves[k]:
                new_rem = _take(rem, use, 1) if pattern.gain <= self.cap else None
                new_owners = None if new_rem is None else _own(owners, group, pattern.rule_pos)
                if new_owners is not None:
                    bits |= (self._reach(self._state(ci, new_rem, new_owners, k)) << pattern.gain) & self.mask
        self.reach_memo[state] = bits
        return bits

    def _walk_to(self, state, target):
        """Rebuild a selection reaching exactly `target`: at each state take the first move,
        in canonical order (promotions, then 'no promotion'), that can still reach it."""
        counts = {}
        while True:
            ci, rem, owners, k = state
            if k is None:
                if ci + 1 == len(self.components):
                    return counts
                state = self._start(ci + 1)
                continue
            moves = []
            for pattern, use, group, _ in self.components[ci].moves[k]:
                new_rem = _take(rem, use, 1) if pattern.gain <= target else None
                new_owners = None if new_rem is None else _own(owners, group, pattern.rule_pos)
                if new_owners is not None:
                    moves.append((pattern, pattern.gain, self._state(ci, new_rem, new_owners, k)))
            moves.append((None, 0, self._state(ci, rem[:k] + (rem[k] - 1,) + rem[k + 1:], owners, k)))
            for pattern, gain, nxt in moves:
                if self._reach(nxt) >> (target - gain) & 1:
                    if pattern is not None:
                        counts[pattern] = counts.get(pattern, 0) + 1
                    target -= gain
                    state = nxt
                    break
            else:
                raise RuntimeError("selection_under: target saving is not reachable from this search")   # never loop forever

    # ---------- safety net ----------

    def _fallback(self, patterns, cap):
        """Past the budget: the better of a greedy pass and an exact re-solve over a thinned
        pattern set (each class keeps its single-unit patterns and its best few multi-unit
        ones) on a small budget. Always valid, never claimed optimal."""
        options = [self._greedy(patterns, cap)]
        exact = self._milp(patterns, cap)
        if exact is not None:
            if exact.optimal:
                return exact                                # proven: no need for the heuristics
            options.append(exact)
        if self.thin_on_overrun:
            kept, per_class = [], {}
            for p in sorted(patterns, key=lambda p: (-p.gain, self.rank[p])):
                first = p.use[0][0]
                if p.units == 1 or per_class.get(first, 0) < FALLBACK_KEEP:
                    kept.append(p)
                    per_class[first] = per_class.get(first, 0) + (p.units > 1)
            allowance = min(FALLBACK_BUDGET, self.budget.fallback_left)
            if allowance > 0:
                narrow = Search(self.classes, sorted(kept, key=self.rank.get), Budget(allowance), False)
                try:
                    found = narrow.best() if cap is None else narrow.selection_under(narrow.savings_under([cap])[0])
                    options.append(replace(found, optimal=False))
                except BudgetExceeded:
                    pass
                self.budget.fallback_left -= allowance - max(narrow.budget.left, 0)
        return max(options, key=lambda s: s.saving)        # equal savings: greedy (listed first)

    def _milp(self, patterns, cap):
        """The integer-program answer (engine/milp.py), or None if scipy is missing or the model is too big."""
        if cap is not None and not CAPPED_MILP:
            return None                                     # capped solves are subset-sum hard: keep the bounded fallback
        found = milp.solve(self.room, patterns, self.rank, self.group_of, cap)
        if found is None:
            return None
        counts, proven = found
        apps, vector = self._ordered(counts)
        return Selection(sum(p.gain * n for p, n in counts.items()), vector, apps, proven)

    def _greedy(self, patterns, cap):
        """Last resort: best saving per unit first. Deterministic, valid, not optimal."""
        room, owners, saving, counts = list(self.room), (), 0, {}
        for p in sorted(patterns, key=lambda p: (-(p.gain * EQUAL_SHARES // p.units), self.rank[p])):
            while all(room[c] >= k for c, k in p.use) and (cap is None or saving + p.gain <= cap):
                new_owners = _own(owners, p.group, p.rule_pos)
                if new_owners is None:
                    break
                for c, k in p.use:
                    room[c] -= k
                owners, saving = new_owners, saving + p.gain
                counts[p] = counts.get(p, 0) + 1
        apps, vector = self._ordered(counts)
        return Selection(saving, vector, apps, False)
