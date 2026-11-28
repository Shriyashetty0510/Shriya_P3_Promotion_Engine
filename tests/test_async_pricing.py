import asyncio
from async_pricing import AsyncPricing
from service import Store

def test_async_quote_replay_and_activation(tmp_path):
    async def run():
        a=Store(str(tmp_path/'test.db')); b=Store(a.url)
        x=AsyncPricing(a); y=AsyncPricing(b)
        cart={'lines':[{'sku':'a','price':1000,'qty':1}]}
        v=a.publish([{'id':'a','type':'percent_off','target':{'sku':'a'},'percent':10}])
        quotes=await asyncio.gather(*(x.price(cart) for _ in range(30)))
        assert all(q['version']==v and q['total']==900 and b.replay(q['id'])['matches'] for q in quotes)
        w=b.publish([])
        assert (await x.price(cart,durable=False))['version']==w
        try: await y.price(cart,expected=v,durable=False)
        except RuntimeError: pass
        else: raise AssertionError('stale version accepted')
    asyncio.run(run())

def test_async_writer_commit_and_failure(tmp_path):
    async def run():
        a=Store(str(tmp_path/'batch.db')); b=Store(a.url)
        x=AsyncPricing(a); await x.start()
        try:
            cart={'lines':[{'sku':'a','price':1000,'qty':1}]}
            quotes=await asyncio.gather(*(x.price(cart) for _ in range(200)))
            assert len({q['id'] for q in quotes})==200
            assert all(b.replay(q['id'])['matches'] for q in quotes)
            with a.tx() as c:
                c.execute('DROP TABLE quotes')
            try: await x.price(cart)
            except Exception: pass
            else: raise AssertionError('acknowledged failed write')
        finally: await x.close()
    asyncio.run(run())
