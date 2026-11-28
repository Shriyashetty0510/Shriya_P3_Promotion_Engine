from engine import price_cart

def rule(id,amount,**kw):
    return dict(id=id,type='fixed_off',target={'sku':'a'},amount=amount,**kw)

def cart(*prices):
    return {'lines':[{'sku':'a','qty':1,'price':p} for p in prices]}

def test_stack_base_and_overlay():
    rules=[rule('A',100),rule('B',200,stackable=True),dict(id='C',type='percent_off',target={'sku':'a'},percent=10,stackable=True)]
    q=price_cart(cart(1000),rules)
    assert q['total']==630 and q['line_discounts']==[370]
    assert q==price_cart(cart(1000),rules[::-1])

def test_stack_exclusive_and_threshold():
    rules=[rule('A',300,exclusive_group='g'),rule('B',200,stackable=True,exclusive_group='g'),dict(id='T',type='spend_threshold',min_spend=800,amount=400)]
    assert price_cart(cart(1000),rules)['total']==400

def test_stack_with_bundle():
    rules=[dict(id='bundle',type='bundle_price',items=[{'sku':'a','qty':2}],price=1000),rule('B',100,stackable=True)]
    q=price_cart(cart(1000,1000),rules)
    assert q['total']==800 and sum(q['line_discounts'])==1200

def test_stack_never_negative():
    assert price_cart(cart(100),[rule('A',90),rule('B',90,stackable=True)])['total']==0

def test_many_independent_overlays():
    rules=[rule(str(i),1,stackable=True) for i in range(500)]
    q=price_cart(cart(*([1000]*30)),rules)
    assert q['total']==15000 and sum(q['line_discounts'])==15000

def test_stackable_bundle():
    rules=[rule('A',100),dict(id='B',type='bundle_price',items=[{'sku':'a','qty':2}],price=1000,stackable=True),rule('C',100,stackable=True)]
    q=price_cart(cart(1000,1000),rules)
    assert q['total']==800 and sum(q['line_discounts'])==1200
    assert q==price_cart(cart(1000,1000),rules[::-1])

def test_stackable_bogo():
    rules=[rule('A',100),dict(id='B',type='buy_x_get_y',buy={'sku':'a','qty':2},get={'sku':'a','qty':1},stackable=True)]
    q=price_cart(cart(1000,800,600,400,300,200),rules)
    assert q['total']==2100 and sum(q['line_discounts'])==1200

def test_stackable_bundle_exclusive():
    rules=[rule('A',100,exclusive_group='g'),dict(id='B',type='bundle_price',items=[{'sku':'a','qty':2}],price=1000,stackable=True,exclusive_group='g')]
    assert price_cart(cart(1000,1000),rules)['total']==1000
