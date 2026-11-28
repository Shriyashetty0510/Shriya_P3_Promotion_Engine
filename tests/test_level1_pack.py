"""Independent specification fixtures. Not organiser-provided."""
import pytest
from engine import price_cart
from service import Store

def c(*ps): return {'lines':[{'sku':chr(97+i),'category':'food' if i<2 else 'drink','qty':1,'price':p} for i,p in enumerate(ps)]}
def f(id,sku,amount,**kw): return dict(id=id,type='fixed_off',target={'sku':sku},amount=amount,**kw)
def p(id,sku,percent,**kw): return dict(id=id,type='percent_off',target={'sku':sku},percent=percent,**kw)
def b(id,price,*skus): return dict(id=id,type='bundle_price',price=price,items=[{'sku':s,'qty':skus.count(s)} for s in sorted(set(skus))])
def g(id,buy,get): return dict(id=id,type='buy_x_get_y',buy={'sku':buy,'qty':1},get={'sku':get,'qty':1})
def t(id,minimum,amount,**kw): return dict(id=id,type='spend_threshold',min_spend=minimum,amount=amount,**kw)
def cat(id,kind,category,**kw): return dict(id=id,type=kind,target={'category':category},**kw)
# Expected totals are arithmetic literals, not outputs captured from the engine.
CASES=[
('greedy_bundle_vs_two',c(1000,1000),[b('B',1400,'a','b'),f('A','a',400),f('C','b',400)],1200,{'A','C'}),
('greedy_overlap_chain',c(1000,1000,1000,1000),[b('M',1300,'b','c'),b('L',1500,'a','b'),b('R',1500,'c','d')],3000,{'L','R'}),
('greedy_threshold_lost',c(1000),[f('A','a',400),t('T',1000,600)],400,{'T'}),
('greedy_group_conflict',c(1000,1000),[f('A','a',600,exclusive_group='g'),f('B','b',500,exclusive_group='g'),f('C','a',400)],1100,{'B','C'}),
('greedy_bogo_vs_two',c(1000,600),[g('G','a','b'),f('A','a',400),f('B','b',300)],900,{'A','B'}),
('greedy_three_unit_bundle',c(1000,1000,1000),[b('B',2200,'a','b','c'),f('A','a',300),f('C','b',300),f('D','c',300)],2100,{'A','C','D'}),
('greedy_bundle_and_threshold',c(1000,1000),[b('B',1400,'a','b'),f('A','a',400),t('T',1600,500)],1100,{'A','T'}),
('greedy_bogo_overlap',c(1000,700,600,1000),[g('M','a','b'),g('L','a','c'),g('R','d','b')],2000,{'L','R'}),
('empty_rules',c(1000),[],1000,set()),
('percent_item',c(1000,500),[p('P','a',20)],1300,{'P'}),
('percent_category',c(1000,500,200),[cat('P','percent_off','food',percent=20)],1400,{'P'}),
('fixed_category',c(1000,500,200),[cat('F','fixed_off','food',amount=100)],1500,{'F'}),
('fixed_cap',c(100),[f('F','a',500)],0,{'F'}),
('percent_zero',c(100),[p('P','a',0)],100,set()),
('percent_full',c(100),[p('P','a',100)],0,{'P'}),
('missing_sku',c(100),[f('F','z',100)],100,set()),
('missing_category',c(100),[cat('F','fixed_off','other',amount=50)],100,set()),
('quantity',{'lines':[{'sku':'a','qty':3,'price':100}]},[f('F','a',20)],240,{'F'}),
('bogo_missing_buy',c(100),[g('G','z','a')],100,set()),
('bogo_distinct',c(1000,200),[g('G','a','b')],1000,{'G'}),
('bogo_cheapest',{'lines':[{'sku':'a','qty':1,'price':x} for x in (100,300)]},[g('G','a','a')],300,{'G'}),
('bogo_same_qty',{'lines':[{'sku':'a','qty':3,'price':100}]},[g('G','a','a')],200,{'G'}),
('bundle_complete',c(100,200),[b('B',250,'a','b')],250,{'B'}),
('bundle_missing',c(100),[b('B',50,'a','b')],100,set()),
('bundle_not_saving',c(100,200),[b('B',300,'a','b')],300,set()),
('threshold_below',c(999),[t('T',1000,100)],999,set()),
('threshold_equal',c(1000),[t('T',1000,100)],900,{'T'}),
('threshold_above',c(1001),[t('T',1000,100)],901,{'T'}),
('threshold_spread',c(1000,1000,1000),[t('T',1,1000)],2000,{'T'}),
('exclusive_same_unit',c(1000),[p('P','a',10,exclusive_group='g'),p('Q','a',15,exclusive_group='g')],850,{'Q'}),
('priority_tie',c(1000),[f('A','a',100),f('B','a',100,priority=5)],900,{'B'}),
('id_tie',c(1000),[f('B','a',100),f('A','a',100)],900,{'A'}),
('nonstackable',c(1000),[f('A','a',100),f('B','a',200)],800,{'B'}),
('stackable',c(1000),[f('A','a',100),f('B','a',200,stackable=True)],700,{'A','B'}),
('order_percent',c(1000),[dict(id='T',type='spend_threshold',min_spend=1000,percent=10)],900,{'T'}),
('order_exclusive',c(1000),[f('A','a',100,exclusive_group='g'),t('T',1,200,exclusive_group='g')],800,{'T'}),
]
@pytest.mark.parametrize('name,cart,rules,total,winners',CASES,ids=[x[0] for x in CASES])
def test_golden(name,cart,rules,total,winners):
    q=price_cart(cart,rules,version=12)
    assert q['total']==total
    assert {a['rule'] for a in q['applied']}==winners
    assert {a['rule'] for a in q['rejected']}=={r['id'] for r in rules}-winners
    assert all(a['reason'] for a in q['rejected'])
    assert sum(q['line_discounts'])==q['discount']==q['subtotal']-total
    assert q['version']==12 and q==price_cart(cart,rules[::-1],version=12)
    if name=='threshold_spread': assert q['line_discounts']==[333,333,334]

@pytest.mark.parametrize('scenario',['nth_first','nth_second','once_repeated','once_expired'])
def test_customer_golden(tmp_path,scenario):
    s=Store(str(tmp_path/'db')); now=1000
    nth=scenario.startswith('nth'); rule=dict(id='R',type='nth_visit',nth=2,amount=100) if nth else dict(id='R',type='once_per_30_days',amount=100)
    s.publish([rule]); cart=c(1000)
    if scenario!='nth_first':
        q=s.quote(cart,'customer',now); o=s.reserve(q['id'],now); s.transition(o['order_id'],'confirmed',now+1)
    q=s.quote(cart,'customer',now+2+(2592000 if scenario=='once_expired' else 0))
    expected=900 if scenario in ('nth_second','once_expired') else 1000
    assert q['total']==expected and sum(q['line_discounts'])==1000-expected
    assert ({a['rule'] for a in q['applied']}=={'R'})==(expected==900)
    if expected==1000: assert any(a['rule']=='R' and a['reason'] for a in q['rejected'])
