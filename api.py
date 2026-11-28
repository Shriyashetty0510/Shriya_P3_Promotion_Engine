import os
from fastapi import FastAPI, HTTPException
from service import Store, dump
from fastapi.responses import Response

app=FastAPI(title='P3 Promotion Engine')
store=Store(os.getenv('DATABASE_URL','p3.db'))
from async_pricing import AsyncPricing
pricing=AsyncPricing(store)

@app.on_event("startup")
async def startup(): await pricing.start()

@app.on_event("shutdown")
async def shutdown(): await pricing.close()

async def async_call(fn,*args):
    try: return await fn(*args)
    except KeyError as e: raise HTTPException(404,str(e)) from e
    except (ValueError,TypeError) as e: raise HTTPException(400,str(e)) from e

def call(fn,*args):
    try: return fn(*args)
    except KeyError as e: raise HTTPException(404,str(e)) from e
    except (ValueError,TypeError) as e: raise HTTPException(400,str(e)) from e

@app.get('/health')
def health(): return {'status':'ok'}
@app.post('/versions')
def publish(body:dict): return {'version':call(store.publish,body['rules'])}
@app.post('/quotes')
async def quote(body:dict):
    result = await async_call(pricing.price,body['cart'],body.get('customer',''))
    return Response(dump(result), media_type='application/json')
@app.get('/quotes/{qid}/replay')
def replay(qid:str): return call(store.replay,qid)
@app.post('/quotes/{qid}/redeem')
def redeem(qid:str): return call(store.reserve,qid)
@app.post('/orders/{oid}/confirm')
def confirm(oid:str): return call(store.transition,oid,'confirmed')
@app.post('/orders/{oid}/cancel')
def cancel(oid:str): return call(store.transition,oid,'cancelled')
@app.post('/orders/{oid}/refund')
def refund(oid:str,body:dict): return call(store.refund,oid,body['line'],body['qty'])
@app.post('/simulate')
def simulate(body:dict): return call(store.simulate,body['rules'],body['start'],body['end'])

@app.post('/pricing-contexts')
async def pricing_context(body:dict):
    try: return await async_call(pricing.open_context,body.get('customer',''),body.get('version'))
    except RuntimeError as e: raise HTTPException(503,str(e)) from e

# Ordinary preview remains authoritative; explicit contexts are indicative only.
@app.post('/preview')
async def price_preview(body:dict):
    if 'context_id' in body:
        return await async_call(pricing.preview_context,body['cart'],body['context_id'],body.get('customer',''),body.get('version'))
    try: return await async_call(pricing.price,body['cart'],body.get('customer',''),body.get('version'),False)
    except RuntimeError as e: raise HTTPException(503,str(e)) from e

@app.get('/versions/active')
def active_version():
    with store.tx(False) as c:
        return {'version':store.snapshot(c).version}
