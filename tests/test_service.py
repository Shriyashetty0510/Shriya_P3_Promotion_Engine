from concurrent.futures import ThreadPoolExecutor
from service import Store
import pytest

CART={'lines':[{'sku':'a','qty':1,'price':1000} for _ in range(3)]}
RULE={'id':'once','type':'once_per_30_days','amount':1000}

def test_replay_refund_simulate(tmp_path):
    s=Store(str(tmp_path/'db')); s.publish([RULE]); q=s.quote(CART,'a',1000)
    assert q['line_discounts']==[333,333,334]
    s.publish([]); assert s.replay(q['id'])['matches']
    o=s.reserve(q['id'],1000); s.transition(o['order_id'],'confirmed',1001)
    assert s.refund(o['order_id'],2,1)['refund']==666
    with pytest.raises(ValueError): s.refund(o['order_id'],2,1)
    assert s.simulate([],0,2000)=={'orders':1,'old_total':2000,'draft_total':3000,'difference':1000}

def test_concurrent(tmp_path):
    path=str(tmp_path/'db'); a=Store(path); b=Store(path); a.publish([RULE])
    quotes=[a.quote(CART,'same',1000)['id'] for _ in range(200)]
    def run(pair):
        i,q=pair; return (a if i%2 else b).reserve(q,1000)
    with ThreadPoolExecutor(max_workers=16) as pool: results=list(pool.map(run,enumerate(quotes)))
    assert sum(bool(r['claims']) for r in results)==1
    assert sum(r['total']==2000 for r in results)==1

def test_expiry_and_visit(tmp_path):
    s=Store(str(tmp_path/'db')); s.publish([RULE,{'id':'visit','type':'nth_visit','nth':2,'amount':200,'stackable':True}])
    q=s.quote(CART,'a',1000); o=s.reserve(q['id'],1000,1)
    assert s.quote(CART,'a',1000)['discount']==0
    q=s.quote(CART,'a',1002); assert q['discount']==1000
    o=s.reserve(q['id'],1002); s.transition(o['order_id'],'confirmed',1003)
    assert s.quote(CART,'a',1004)['discount']==200
    assert s.quote(CART,'a',1003+2592000)['discount']==1000

def test_publish_replay(tmp_path):
    s=Store(str(tmp_path/'db')); t=Store(s.url); s.publish([{'id':'a','type':'spend_threshold','min_spend':0,'amount':100}])
    def quote(i): return t.quote(CART)
    with ThreadPoolExecutor(max_workers=8) as p:
        futures=[p.submit(quote,i) for i in range(200)]
        v=s.publish([{'id':'b','type':'spend_threshold','min_spend':0,'amount':200}])
        results=[f.result() for f in futures]
    for q in results:
        assert q['discount']==(200 if q['version']==v else 100)
        assert s.replay(q['id'])['matches']

def test_nth_concurrent_and_simulation(tmp_path):
    a=Store(str(tmp_path/'db')); b=Store(a.url)
    rule={'id':'visit','type':'nth_visit','nth':1,'amount':200}
    a.publish([rule]); qs=[a.quote(CART,'same',1000)['id'] for _ in range(20)]
    with ThreadPoolExecutor(max_workers=8) as pool:
        results=list(pool.map(lambda q:b.reserve(q,1000),qs))
    winners=[r for r in results if r['discount']==200]; assert len(winners)==1
    a.transition(winners[0]['order_id'],'confirmed',1001)
    assert a.simulate([rule],0,2000)=={'orders':1,'old_total':2800,'draft_total':2800,'difference':0}

def test_preview_no_database(tmp_path,monkeypatch):
    from preview import Preview
    s=Store(str(tmp_path/'db')); s.publish([RULE]); p=Preview(s); p.refresh()
    def fail(*a,**k): raise AssertionError('database access')
    monkeypatch.setattr(s,'tx',fail)
    assert p.price(CART,'a',1000)['discount']==1000

def test_cancel_expired_retry_and_month_boundary(tmp_path):
    from datetime import datetime, timezone
    s=Store(str(tmp_path/'db')); s.publish([{'id':'nth','type':'nth_visit','nth':1,'amount':100}])
    t=int(datetime(2026,1,31,23,59,59,tzinfo=timezone.utc).timestamp())
    q=s.quote(CART,'a',t); o=s.reserve(q['id'],t)
    with pytest.raises(ValueError): s.transition(o['order_id'],'confirmed',t+1)
    s.transition(o['order_id'],'cancelled',t+1)
    with pytest.raises(ValueError): s.reserve(q['id'],t+1)
    q=s.quote(CART,'a',t+1); assert q['discount']==100
    s.reserve(q['id'],t+1,1)
    with pytest.raises(ValueError): s.reserve(q['id'],t+2)
    assert s.quote(CART,'a',t+2)['discount']==100

def test_preview_version_pin(tmp_path):
    from preview import Preview
    s=Store(str(tmp_path/'db')); p=Preview(s); p.refresh()
    v=s.publish([RULE])
    with pytest.raises(RuntimeError): p.price(CART,version=v)
    p.refresh(); assert p.price(CART,version=v)['version']==v
