import asyncio
import pytest
from async_pricing import AsyncPricing
from service import Store


def test_prepared_preview_no_db_and_authoritative_quote_unchanged(tmp_path, monkeypatch):
    async def run():
        store = Store(str(tmp_path/'session.db'))
        pricing = AsyncPricing(store)
        v = store.publish([{'id':'a','type':'percent_off','target':{'sku':'a'},'percent':10}])
        ctx = await pricing.open_context('customer', v)
        token = ctx['context_id']
        w = store.publish([])
        def fail(*args, **kwargs):
            raise AssertionError('database access during pinned preview')
        with monkeypatch.context() as m:
            m.setattr(store,'tx',fail)
            m.setattr(store,'run',fail)
            m.setattr(pricing,'inputs',fail)
            carts = [{'lines':[{'sku':'a','price':p,'qty':1}]} for p in (100,200,300,400)]
            results = await asyncio.gather(*(pricing.preview_context(c,token,'customer',v) for c in carts))
            assert [r['total'] for r in results] == [90,180,270,360]
            assert all(r['version']==v and r['indicative'] for r in results)
            with pytest.raises(ValueError): await pricing.preview_context(carts[0],token,'another')
            with pytest.raises(ValueError): await pricing.preview_context(carts[0],token,'customer',w)
        q = await pricing.price(carts[0], 'customer')
        assert q['version']==w and q['total']==100 and store.replay(q['id'])['matches']
        pricing.context_ttl = 0
        dead = await pricing.open_context()
        with pytest.raises(KeyError): await pricing.preview_context(carts[0],dead['context_id'])
    asyncio.run(run())


def test_context_capacity_and_replica_locality(tmp_path):
    async def run():
        store = Store(str(tmp_path/'bounded.db'))
        a,b = AsyncPricing(store),AsyncPricing(store)
        a.context_limit=2
        first = await a.open_context()
        await a.open_context()
        last = await a.open_context()
        assert len(a.prepared)==2
        for replica, token in [(a,first['context_id']),(b,last['context_id'])]:
            with pytest.raises(KeyError): await replica.preview_context({'lines':[]},token)
    asyncio.run(run())
