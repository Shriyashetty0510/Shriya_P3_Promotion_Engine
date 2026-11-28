import asyncio
from async_pricing import AsyncPricing
from service import Store


def test_pinned_pricing_without_database(tmp_path, monkeypatch):
    async def run():
        store = Store(str(tmp_path / 'offline.db'))
        pricing = AsyncPricing(store)
        v = store.publish([{'id':'a','type':'percent_off','target':{'sku':'a'},'percent':10}])
        context = await pricing.prepare()
        assert context.index.version == v
        store.publish([])
        def unavailable(*args, **kwargs):
            raise AssertionError('database accessed during calculation')
        monkeypatch.setattr(Store, 'tx', unavailable)
        monkeypatch.setattr(Store, 'run', unavailable)
        # Distinct previously unseen carts, not cached results.
        for price in (1000, 2000, 3000):
            cart = {'lines':[{'sku':'a','price':price,'qty':1}]}
            result = pricing.evaluate(cart, context)
            assert result['total'] == price * 9 // 10
            assert result['version'] == v
    asyncio.run(run())
