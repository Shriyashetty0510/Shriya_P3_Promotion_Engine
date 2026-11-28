"""Two-process acceptance: exact version fingerprints and cross-branch claims."""
import concurrent.futures as cf
import os, time, uuid
import httpx

urls=os.getenv('REPLICA_URLS','http://localhost:8000,http://localhost:8001').split(',')
with httpx.Client(timeout=30) as c:
    for url in urls:
        for i in range(60):
            try:
                if c.get(url+'/health').is_success: break
            except httpx.HTTPError: pass
            time.sleep(1)
        else: raise RuntimeError('API not ready')
    def post(url,path,body=None):
        r=c.post(url+path,json=body); r.raise_for_status(); return r.json()
    def quote(i,body): return post(urls[i%2],'/quotes',body)
    def fingerprint(q): return {k:v for k,v in q.items() if k not in ('id','matches')}
    cart={'lines':[{'sku':'a','qty':1,'price':1000},{'sku':'b','qty':1,'price':1000}]}
    body={'cart':cart}
    def rules(a,b): return [{'id':'a','type':'fixed_off','target':{'sku':'a'},'amount':a},{'id':'b','type':'fixed_off','target':{'sku':'b'},'amount':b}]
    v1=post(urls[0],'/versions',{'rules':rules(100,200)})['version']
    old=quote(0,body); assert old['line_discounts']==[100,200]
    with cf.ThreadPoolExecutor(max_workers=24) as p:
        history=list(p.map(lambda i:quote(i,body),range(200)))
        pending=[p.submit(quote,i,body) for i in range(200)]
        v2=post(urls[1],'/versions',{'rules':rules(200,100)})['version']
        new=quote(1,body); assert new['line_discounts']==[200,100]
        assert v2==v1+1
        mixed=[f.result() for f in pending]
        after=list(p.map(lambda i:quote(i,body),range(40)))
    expected={v1:fingerprint(old),v2:fingerprint(new)}
    for q in mixed: assert fingerprint(q)==expected[q['version']]
    assert all(q['version']==v2 and fingerprint(q)==expected[v2] for q in after)
    for i,q in enumerate(history):
        r=c.get(urls[(i+1)%2]+'/quotes/'+q['id']+'/replay'); r.raise_for_status(); replay=r.json()
        assert replay['matches'] and fingerprint(replay)==fingerprint(q)
    print('Atomic publish: 200 overlapping quotes, 40 post-commit quotes, 200 cross-replica replays; observed versions:', sorted({q['version'] for q in mixed}))
    post(urls[0],'/versions',{'rules':[{'id':'once','type':'once_per_30_days','amount':100}]})
    body={'customer':str(uuid.uuid4()),'cart':cart}
    with cf.ThreadPoolExecutor(max_workers=24) as p:
        qs=list(p.map(lambda i:quote(i,body),range(200)))
        assert all(q['discount']==100 for q in qs)
        orders=list(p.map(lambda i:post(urls[(i+1)%2],'/quotes/'+qs[i]['id']+'/redeem'),range(200)))
    winners=[o for o in orders if o['claims']==['once']]
    assert len(winners)==1 and winners[0]['discount']==100
    assert len({o['order_id'] for o in orders})==200
    for o in orders:
        if not o['claims']:
            assert o['total']==2000 and {'rule':'once','reason':'customer_not_eligible'} in o['rejected']
    win=winners[0]; post(urls[1],'/orders/'+win['order_id']+'/confirm')
    assert quote(0,body)['discount']==0 and quote(1,body)['discount']==0
    assert quote(1,{**body,'customer':str(uuid.uuid4())})['discount']==100
    assert c.post(urls[0]+'/quotes/'+win['quote_id']+'/redeem').status_code==400
    print('200 cross-branch redemptions: one winner, 199 full-price orders with rejection traces; confirmation and customer isolation passed')
