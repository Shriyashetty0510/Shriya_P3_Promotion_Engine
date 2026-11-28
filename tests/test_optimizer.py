import random
from engine import price_cart, spread_discount
from engine.pricing import _expand, _apply_rule, _order_saving
from engine.index import RuleIndex
from tests.test_index import _cart, _rule


def test_against_exhaustive_oracle():
    rng = random.Random(44)
    for _ in range(1000):
        cart = _cart(rng)
        rules = [_rule(rng, i) for i in range(rng.randint(0, 8))]
        idx = RuleIndex(rules)
        items, orders, _ = idx.select(cart)
        units = _expand(cart)
        subtotal = sum(u['price'] for u in units)
        def brute(free, remaining, blocked, saved):
            best = saved + max([0] + [_order_saving(r, subtotal-saved) for r in orders
                                      if r.get('exclusive_group') not in blocked])
            for r in remaining:
                g = r.get('exclusive_group')
                if g in blocked:
                    continue
                res = _apply_rule(r, free)
                if res:
                    gain, used = res
                    best = max(best, brute([u for u in free if u['id'] not in used],
                        [x for x in remaining if x is not r], blocked | ({g} if g else set()), saved+gain))
            return best
        actual = price_cart(cart, idx)
        assert actual['discount'] >= brute(units, items, set(), 0)
        assert sum(actual['line_discounts']) == actual['discount']


def test_dense_independent_rules():
    cart = {'lines': [{'sku': str(i), 'qty': 1, 'price': 1000} for i in range(30)]}
    rules = [{'id': str(i), 'type': 'percent_off', 'target': {'sku': str(i%200)},
              'percent': 10+i//200} for i in range(500)]
    assert price_cart(cart, RuleIndex(rules))['discount'] == 3600


def test_random_spread():
    rng = random.Random(12)
    for _ in range(2000):
        lines = [rng.randint(1, 100000) for _ in range(rng.randint(1,30))]
        d = rng.randint(0, sum(lines))
        shares = spread_discount(d, lines)
        assert sum(shares) == d
        assert all(0 <= s <= a for s,a in zip(shares,lines))
        assert shares == spread_discount(d,lines)


def test_duplicate_sku_lines():
    cart = {'lines': [{'sku':'a','qty':1,'price':1000},{'sku':'a','qty':1,'price':2000}]}
    result = price_cart(cart,[{'id':'P','type':'percent_off','target':{'sku':'a'},'percent':10}])
    assert result['line_discounts'] == [100,200]


def test_partial_discount_preserves_threshold():
    cart={'lines':[{'sku':'a','price':1000,'qty':3}]}
    rules=[{'id':'P','type':'percent_off','target':{'sku':'a'},'percent':20},
           {'id':'T','type':'spend_threshold','min_spend':2700,'amount':1000}]
    assert price_cart(cart,rules)['total']==1800


def test_quantity_compression_and_repeated_bogo():
    cart={'lines':[{'sku':'a','price':1000,'qty':30}]}
    rules=[{'id':'B','type':'buy_x_get_y','buy':{'sku':'a','qty':2},'get':{'sku':'a','qty':1}}]
    assert price_cart(cart,rules)['total']==20000


def test_all_500_rules_overlap():
    cart={'lines':[{'sku':str(i),'category':'food','price':1000,'qty':1} for i in range(30)]}
    rules=[{'id':str(i),'type':'percent_off','target':{'category':'food'},'percent':1+i%50} for i in range(500)]
    assert price_cart(cart,rules)['total']==15000


def test_independent_unit_assignment_oracle():
    from itertools import product
    rng=random.Random(98)
    for _ in range(200):
        prices=[rng.randint(100,1000) for _ in range(4)]
        cart={'lines':[{'sku':str(i),'category':'food','price':p,'qty':1} for i,p in enumerate(prices)]}
        rules=[{'id':str(i),'type':'percent_off','target':{'category':'food'},'percent':rng.randint(1,50),'exclusive_group':rng.choice(['g','h',None])} for i in range(3)]
        threshold={'id':'T','type':'spend_threshold','min_spend':rng.randint(100,sum(prices)),'amount':500}
        best=0
        for assignment in product(range(-1,3),repeat=4):
            chosen={i for i in assignment if i>=0}; groups=[rules[i]['exclusive_group'] for i in chosen if rules[i]['exclusive_group'] is not None]
            if len(groups)!=len(set(groups)): continue
            saving=sum(p*rules[i]['percent']//100 for p,i in zip(prices,assignment) if i>=0)
            base=sum(prices)-saving
            best=max(best,saving+(min(500,base) if base>=threshold['min_spend'] else 0))
        assert price_cart(cart,rules+[threshold])['discount']==best
