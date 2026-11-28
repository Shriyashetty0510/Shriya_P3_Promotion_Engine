"""Supplementary specification boundary tests; expectations independent of engine."""
import pytest
from engine import price_cart
from tests.test_level1_pack import c,f,p,b,g,t,cat
from service import Store

@pytest.mark.parametrize('prices', [(),(0,), (0,0,0), (1,), (1,2,3), (10**12,)])
def test_money_boundaries(prices):
    cart=c(*prices)
    for rules,expected in [([],sum(prices)),([cat('P','percent_off','food',percent=100)],sum(prices[2:])),([t('T',0,10**15)],0)]:
        q=price_cart(cart,rules)
        assert q['total']==expected
        assert sum(q['line_discounts'])==sum(prices)-expected
        assert all(0<=d<=v for d,v in zip(q['line_discounts'],prices))

@pytest.mark.parametrize('qty',range(1,10))
@pytest.mark.parametrize('buy,get',[(1,1),(2,1),(2,2),(3,2)])
def test_bogo_quantity_edges(qty,buy,get):
    cart={'lines':[{'sku':'a','qty':qty,'price':101}]}
    rule=dict(id='G',type='buy_x_get_y',buy={'sku':'a','qty':buy},get={'sku':'a','qty':get})
    q=price_cart(cart,[rule]); assert q['total']==101*(qty-qty//(buy+get)*get)

@pytest.mark.parametrize('qty',range(1,9))
def test_repeat_bundle(qty):
    cart={'lines':[{'sku':'a','qty':qty,'price':101}]}
    q=price_cart(cart,[b('B',150,'a','a')]); assert q['total']==qty*101-(qty//2)*52

@pytest.mark.parametrize('price',range(1,15))
@pytest.mark.parametrize('percent',[1,33,50,99,100])
def test_rounding_per_unit(price,percent):
    cart={'lines':[{'sku':'a','qty':3,'price':price}]}
    q=price_cart(cart,[p('P','a',percent)]); assert q['total']==3*(price-price*percent//100)

@pytest.mark.parametrize('delta',[-1,0,1])
def test_threshold_after_item(delta):
    q=price_cart(c(1100+delta),[f('F','a',100),t('T',1000,200)])
    assert q['total']==(900+delta if delta<0 else 800+delta)

@pytest.mark.parametrize('age',[2591999,2592000,2592001])
def test_once_boundary(tmp_path,age):
    s=Store(str(tmp_path/'db')); s.publish([dict(id='R',type='once_per_30_days',amount=100)])
    q=s.quote(c(1000),'a',1000); o=s.reserve(q['id'],1000); s.transition(o['order_id'],'confirmed',1001)
    assert s.quote(c(1000),'a',1001+age)['total']==(1000 if age<2592000 else 900)
    assert s.quote(c(1000),'b',1001+age)['total']==900

def test_replay_item_trace(tmp_path):
    s=Store(str(tmp_path/'db')); s.publish([f('F','a',100),g('G','a','b')]); q=s.quote(c(1000,500)); s.publish([])
    assert s.replay(q['id'])['matches']
