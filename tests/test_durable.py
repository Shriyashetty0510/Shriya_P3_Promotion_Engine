from concurrent.futures import ThreadPoolExecutor
from service import Store
from durable import QuoteWriter
from preview import Preview
import pytest
CART={'lines':[{'sku':'a','price':1000,'qty':1}]}
def test_group_commit_replay(tmp_path):
    a=Store(str(tmp_path/'db')); b=Store(a.url); writer=QuoteWriter(a)
    with ThreadPoolExecutor(max_workers=16) as pool:
        qs=list(pool.map(lambda _:a.quote(CART,writer=writer),range(200)))
    assert len({q['id'] for q in qs})==200
    assert all(b.replay(q['id'])['matches'] for q in qs)
def test_commit_failure_not_acknowledged(tmp_path,monkeypatch):
    a=Store(str(tmp_path/'db')); writer=QuoteWriter(a)
    from contextlib import contextmanager
    original=a.tx
    @contextmanager
    def fail(write=True,lock=None):
        with original(write,lock) as c:
            yield c
            if write: raise RuntimeError('commit failure')
    monkeypatch.setattr(a,'tx',fail)
    with pytest.raises(RuntimeError): a.quote(CART,writer=writer)
    with a.tx(False) as c: assert a.run(c,'SELECT count(*) FROM quotes').fetchone()[0]==0
def test_active_preview_across_replicas(tmp_path):
    a=Store(str(tmp_path/'db')); b=Store(a.url); p=Preview(b); p.refresh()
    v=a.publish([{'id':'x','type':'fixed_off','target':{'sku':'a'},'amount':100}])
    assert p.coordinated_price(CART)['version']==v
    assert p.coordinated_price(CART)['total']==900
    with pytest.raises(RuntimeError): p.coordinated_price(CART,version=v-1)
