"""Independent exhaustive unit-mask oracle (no production optimizer helpers)."""
import random
from itertools import combinations
from functools import lru_cache
from engine import price_cart
from service import Store
import pytest


def test_mixed_exact_oracle():
    rng=random.Random(20261127)
    for case in range(600):
        n=rng.randint(2,6)
        skus=[rng.choice('ab') for _ in range(n)]
        prices=[rng.randint(1,1000) for _ in range(n)]
        cart={'lines':[{'sku':s,'qty':1,'price':p} for s,p in zip(skus,prices)]}
        rules=[]; candidates=[]
        for j in range(5):
            kind=rng.choice(['percent_off','fixed_off','buy_x_get_y','bundle_price'])
            r={'id':str(j),'type':kind,'exclusive_group':rng.choice([None,None,'g','h'])}
            s=rng.choice('ab'); t=rng.choice('ab')
            if kind in ('percent_off','fixed_off'):
                r.update(target={'sku':s}); r.update({'percent':rng.randint(1,100)} if kind=='percent_off' else {'amount':rng.randint(1,1000)})
                for i in range(n):
                    if skus[i]==s: candidates.append((1<<i,j,prices[i]*r['percent']//100 if kind=='percent_off' else min(prices[i],r['amount'])))
            else:
                if kind=='bundle_price':
                    r.update(items=[{'sku':s,'qty':2}] if s==t else [{'sku':s,'qty':1},{'sku':t,'qty':1}],price=rng.randint(1,1500))
                else: r.update(buy={'sku':s,'qty':1},get={'sku':t,'qty':1})
                for a,b in combinations(range(n),2):
                    if sorted([skus[a],skus[b]])!=sorted([s,t]): continue
                    gain=max(0,prices[a]+prices[b]-r['price']) if kind=='bundle_price' else min(prices[a],prices[b]) if s==t else prices[a] if skus[a]==t else prices[b]
                    candidates.append(((1<<a)|(1<<b),j,gain))
            rules.append(r)
        threshold={'id':'T','type':'spend_threshold','min_spend':rng.randint(0,sum(prices)), 'amount':rng.randint(1,1000),'exclusive_group':rng.choice([None,'g','h'])}
        @lru_cache(None)
        def solve(mask,chosen,saved):
            groups={rules[j]['exclusive_group'] for j in chosen if rules[j]['exclusive_group'] is not None}
            base=sum(prices)-saved
            best=saved+(min(base,threshold['amount']) if base>=threshold['min_spend'] and threshold['exclusive_group'] not in groups else 0)
            for m,j,gain in candidates:
                if mask&m or not gain: continue
                if j not in chosen and rules[j]['exclusive_group'] in groups: continue
                best=max(best,solve(mask|m,chosen|frozenset([j]),saved+gain))
            return best
        expected=solve(0,frozenset(),0)
        actual=price_cart(cart,rules+[threshold]); assert actual['discount']==expected,(case,cart,rules,threshold,actual,expected)
        assert actual==price_cart(cart,list(reversed(rules+[threshold])))
        assert sum(actual['line_discounts'])==expected


def test_repriced_quote_cannot_create_second_order(tmp_path):
    a=Store(str(tmp_path/'db')); b=Store(a.url)
    a.publish([{'id':'once','type':'once_per_30_days','amount':100}])
    q=a.quote({'lines':[{'sku':'a','qty':1,'price':1000}]},'customer',1000)
    o=b.reserve(q['id'],1000)
    with pytest.raises(ValueError): a.reserve(o['quote_id'],1000)
    assert a.reserve(q['id'],1000)==o
