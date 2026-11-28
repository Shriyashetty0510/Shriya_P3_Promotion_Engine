from engine import price_cart
from tests.test_bundle_threshold import thr

def test_order_stack():
    cart={'lines':[{'sku':'a','qty':1,'price':1000}]}
    rules=[thr('A',1,amount=100,stackable=True),thr('B',1,percent=10,stackable=True)]
    r=price_cart(cart,rules); assert r['total']==810; assert sum(r['line_discounts'])==190
    assert r==price_cart(cart,rules[::-1])

def test_order_threshold_and_exclusive():
    cart={'lines':[{'sku':'a','qty':1,'price':1000}]}
    rules=[thr('A',1,amount=200,stackable=True,exclusive_group='g'),thr('B',900,amount=400,stackable=True),thr('C',1,amount=50,stackable=True,exclusive_group='g')]
    assert price_cart(cart,rules)['total']==550

def test_bogo_cheapest_selected_pair():
    cart={'lines':[{'sku':'a','qty':1,'price':p} for p in [100,300]]}
    r=price_cart(cart,[{'id':'B','type':'buy_x_get_y','buy':{'sku':'a','qty':1},'get':{'sku':'a','qty':1}}])
    assert r['line_discounts']==[100,0]

def test_independent_pair_packing():
    from itertools import combinations
    from functools import lru_cache
    import random
    rng=random.Random(918)
    for same in (True,False):
        for _ in range(100):
            skus=['a']*4 if same else ['a','a','b','b']; prices=[rng.randrange(100,1000) for _ in skus]
            cart={'lines':[{'sku':s,'qty':1,'price':p} for s,p in zip(skus,prices)]}
            rules=[{'id':'B','type':'buy_x_get_y','buy':{'sku':'a','qty':1},'get':{'sku':'a' if same else 'b','qty':1}}, {'id':'C','type':'bundle_price','items':[{'sku':'a','qty':2}] if same else [{'sku':'a','qty':1},{'sku':'b','qty':1}],'price':700}, {'id':'D','type':'percent_off','target':{'sku':'a'},'percent':30}]
            candidates=[]
            for i,j in combinations(range(4),2):
                if (skus[i],skus[j]) == (('a','a') if same else ('a','b')):
                    candidates.extend([( (1<<i)|(1<<j),min(prices[i],prices[j]) if same else prices[j]),((1<<i)|(1<<j),max(0,prices[i]+prices[j]-700))])
            candidates.extend((1<<i,p*30//100) for i,p in enumerate(prices) if skus[i]=='a')
            @lru_cache(None)
            def oracle(i,mask):
                if i==len(candidates): return 0
                bits,d=candidates[i]; best=oracle(i+1,mask)
                return max(best,d+oracle(i+1,mask|bits)) if not bits&mask else best
            assert price_cart(cart,rules)['discount']==oracle(0,0)
