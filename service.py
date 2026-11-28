"""Transactional persistence around the pure pricing engine. PostgreSQL in production,
SQLite for local tests. PostgreSQL writes use scoped transaction locks."""
import json
import sqlite3
import time
import uuid
from functools import lru_cache
#from contextlib import contextmanager
from contextlib import contextmanager, closing
from datetime import datetime, timezone
from engine.pricing import price_cart
from engine.index import RuleIndex


def dump(x):
    return json.dumps(x, sort_keys=True, separators=(',', ':'))


class Store:
    def __init__(self, url):
        self.url = url
        self.pg = url.startswith(('postgresql://', 'postgres://'))
        self.cache = {}
        self.pool = None
        if self.pg:
            from psycopg_pool import ConnectionPool
            self.pool = ConnectionPool(self.url, min_size=1, max_size=8, open=True)
        #if not self.pg:
        #   with sqlite3.connect(self.url, timeout=30) as conn:
        #       conn.execute('PRAGMA journal_mode=WAL')
        if not self.pg:
            with closing(sqlite3.connect(self.url, timeout=30)) as conn:
                conn.execute('PRAGMA journal_mode=WAL')
        with self.tx(lock="schema") as c:
            for sql in [
                'CREATE TABLE IF NOT EXISTS versions (id INTEGER PRIMARY KEY, rules TEXT NOT NULL)',
                'CREATE TABLE IF NOT EXISTS active (id INTEGER PRIMARY KEY, version INTEGER NOT NULL)',
                'CREATE TABLE IF NOT EXISTS quotes (id TEXT PRIMARY KEY, version INTEGER NOT NULL, cart TEXT NOT NULL, eligible TEXT NOT NULL, result TEXT NOT NULL, customer TEXT NOT NULL, created BIGINT NOT NULL)',
                'CREATE TABLE IF NOT EXISTS orders (id TEXT PRIMARY KEY, customer TEXT NOT NULL, quote_id TEXT NOT NULL UNIQUE, status TEXT NOT NULL, created BIGINT NOT NULL, expires BIGINT NOT NULL, claims TEXT NOT NULL)',
                'CREATE TABLE IF NOT EXISTS order_results (id TEXT PRIMARY KEY, quote_id TEXT NOT NULL)',
                'CREATE INDEX IF NOT EXISTS orders_customer_idx ON orders(customer)',
                'CREATE TABLE IF NOT EXISTS returns (order_id TEXT NOT NULL, line INTEGER NOT NULL, qty INTEGER NOT NULL, PRIMARY KEY(order_id,line))',
            ]:
                self.run(c, sql)
            self.run(c, 'INSERT INTO versions VALUES (1, ?) ON CONFLICT DO NOTHING', ('[]',))
            self.run(c, 'INSERT INTO active VALUES (1, 1) ON CONFLICT DO NOTHING')

    def run(self, c, sql, args=()):
        return c.execute(sql.replace('?', '%s') if self.pg else sql, args)

    @contextmanager
    def tx(self, write=True, lock=None):
        if self.pg:
            c = self.pool.getconn()
        else:
            c = sqlite3.connect(self.url, timeout=30)
        try:
            if self.pg:
                if write and lock is not None:
                    c.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))', (lock,))
            else:
                c.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
            yield c
            c.commit()
        except BaseException:
            c.rollback()
            raise
        finally:
            if self.pg: self.pool.putconn(c)
            else: c.close()

    @staticmethod
    def normalize(rules):
        result = []
        for r in rules:
            r = dict(r)
            if r['type'] in ('nth_visit', 'once_per_30_days'):
                kind = r['type']
                if kind == 'nth_visit' and (type(r.get('nth')) is not int or r['nth'] < 1):
                    raise ValueError('nth must be positive')
                r = {**r, 'condition': kind, 'type': 'spend_threshold', 'min_spend': r.get('min_spend', 0)}
            result.append(r)
        RuleIndex(result)
        return result

    def publish(self, rules):
        rules = self.normalize(rules)
        with self.tx(lock="publish") as c:
            v = self.run(c, 'SELECT version FROM active WHERE id=1').fetchone()[0] + 1
            self.run(c, 'INSERT INTO versions VALUES (?,?)', (v,dump(rules)))
            self.run(c, 'UPDATE active SET version=? WHERE id=1', (v,))
        return v

    def snapshot(self, c, version=None):
        if version is None:
            version = self.run(c,'SELECT version FROM active WHERE id=1').fetchone()[0]
        if version not in self.cache:
            row = self.run(c,'SELECT rules FROM versions WHERE id=?',(version,)).fetchone()
            if not row:
                raise KeyError('version')
            self.cache[version] = RuleIndex(json.loads(row[0]), version)
        return self.cache[version]

    def eligible(self, c, idx, customer, now):
        rows = self.run(c,'SELECT status,created,expires,claims FROM orders WHERE customer=?',(customer,)).fetchall() if customer else []
        return self.eligible_rows(idx, customer, now, rows)

    @staticmethod
    def eligible_rows(idx, customer, now, rows):
        month = datetime.fromtimestamp(now,timezone.utc).strftime('%Y-%m')
        pending_visit = any(s=='reserved' and e>now and datetime.fromtimestamp(t,timezone.utc).strftime('%Y-%m')==month for s,t,e,cl in rows)
        visits = sum(s=='confirmed' and datetime.fromtimestamp(t,timezone.utc).strftime('%Y-%m')==month for s,t,e,cl in rows)
        blocked = set()
        for r in idx.rules:
            cond = r.get('condition')
            if cond == 'nth_visit' and (not customer or visits+1 != r['nth'] or pending_visit):
                blocked.add(r['id'])
            if cond == 'once_per_30_days' and (not customer or any(r['id'] in json.loads(cl) and ((s=='reserved' and e>now) or (s=='confirmed' and t>now-2592000)) for s,t,e,cl in rows)):
                blocked.add(r['id'])
        return blocked

    @staticmethod
    @lru_cache(maxsize=512)
    def _calculate_cached(cart_json, idx, blocked):
        cart = json.loads(cart_json)
        selected = idx if not blocked else RuleIndex([r for r in idx.rules if r['id'] not in blocked],idx.version)
        out = price_cart(cart,selected)
        out['rejected'].extend({'rule':r,'reason':'customer_not_eligible'} for r in sorted(blocked))
        return dump(out)

    @staticmethod
    def calculate(cart, idx, blocked):
        return json.loads(Store._calculate_cached(dump(cart), idx, frozenset(blocked)))

    def quote(self, cart, customer='', now=None, writer=None):
        now = int(time.time() if now is None else now)
        with self.tx(False) as c:
            idx = self.snapshot(c)
            blocked = self.eligible(c,idx,customer,now)
        result = self.calculate(cart,idx,blocked)
        qid = str(uuid.uuid4())
        row = (qid,idx.version,dump(cart),dump(sorted(blocked)),dump(result),customer,now)
        if writer is not None:
            writer.save(row)
        else:
            with self.tx() as c:
                self.run(c,'INSERT INTO quotes VALUES (?,?,?,?,?,?,?)',row)
        return {'id':qid,**result}

    def get_quote(self,c,qid):
        row = self.run(c,'SELECT version,cart,eligible,result,customer FROM quotes WHERE id=?',(qid,)).fetchone()
        if not row:
            raise KeyError('quote')
        return row[0],json.loads(row[1]),set(json.loads(row[2])),json.loads(row[3]),row[4]

    def replay(self,qid):
        with self.tx(False) as c:
            v,cart,blocked,old,_ = self.get_quote(c,qid)
            idx = self.snapshot(c,v)
        result = self.calculate(cart,idx,blocked)
        return {'id':qid,**result,'matches':result==old}

    def customer_lock(self,c,customer):
        if self.pg:
            self.run(c, 'SELECT pg_advisory_xact_lock(hashtextextended(?, 0))', ('customer:'+customer,))

    def reserve(self,qid,now=None,ttl=300):
        now = int(time.time() if now is None else now)
        if ttl<=0: raise ValueError('positive ttl required')
        with self.tx() as c:
            v,cart,_,old,customer = self.get_quote(c,qid)
            self.customer_lock(c,customer or 'anonymous:'+qid)
            if self.run(c,'SELECT id FROM order_results WHERE quote_id=?',(qid,)).fetchone():
                raise ValueError('final order quote is replay-only')
            existing = self.run(c,'SELECT id,claims,status,expires FROM orders WHERE quote_id=?',(qid,)).fetchone()
            if existing:
                oid, claims, status, expires = existing
                if status == 'cancelled' or (status == 'reserved' and expires <= now):
                    raise ValueError('reservation ended; create a new quote')
                finalid = self.run(c,'SELECT quote_id FROM order_results WHERE id=?',(oid,)).fetchone()[0]
                _,_,_,result,_ = self.get_quote(c,finalid)
                return {'order_id':oid,'quote_id':finalid,'claims':json.loads(claims),**result}
            idx = self.snapshot(c,v)
            blocked = self.eligible(c,idx,customer,now)
            result = self.calculate(cart,idx,blocked)
            claims = [a['rule'] for a in result['applied'] if any(r['id']==a['rule'] and r.get('condition') in ('once_per_30_days','nth_visit') for r in idx.rules)]
            oid = str(uuid.uuid4())
            # Store repriced quote separately; original quote remains immutable.
            finalid = str(uuid.uuid4())
            self.run(c,'INSERT INTO quotes VALUES (?,?,?,?,?,?,?)',(finalid,v,dump(cart),dump(sorted(blocked)),dump(result),customer,now))
            self.run(c,'INSERT INTO orders VALUES (?,?,?,?,?,?,?)',(oid,customer,qid,'reserved',now,now+ttl,dump(claims)))
            self.run(c,'INSERT INTO order_results VALUES (?,?)',(oid,finalid))
        return {'order_id':oid,'quote_id':finalid,'claims':claims,**result}

    def transition(self,oid,status,now=None):
        now = int(time.time() if now is None else now)
        if status not in ('confirmed','cancelled'): raise ValueError('invalid status')
        with self.tx() as c:
            owner = self.run(c,'SELECT customer,quote_id FROM orders WHERE id=?',(oid,)).fetchone()
            if not owner: raise KeyError('order')
            self.customer_lock(c,owner[0] or 'anonymous:'+owner[1])
            row = self.run(c,'SELECT status,expires,created,claims,quote_id FROM orders WHERE id=?',(oid,)).fetchone()
            if not row: raise KeyError('order')
            if row[0]==status: return {'status':status}
            if row[0]!='reserved' or row[1]<=now: raise ValueError('reservation not active')
            if status == 'confirmed':
                v,_,_,_,_ = self.get_quote(c,row[4])
                idx = self.snapshot(c,v)
                nth = any(r.get('condition')=='nth_visit' and r['id'] in json.loads(row[3]) for r in idx.rules)
                if nth and datetime.fromtimestamp(row[2],timezone.utc).strftime('%Y-%m') != datetime.fromtimestamp(now,timezone.utc).strftime('%Y-%m'):
                    raise ValueError('monthly visit reservation crossed month; cancel and requote')
            self.run(c,'UPDATE orders SET status=?,created=? WHERE id=?',(status,now,oid))
        return {'status':status}

    def refund(self,oid,line,qty):
        with self.tx(lock='refund:'+oid) as c:
            row = self.run(c,'SELECT status FROM orders WHERE id=?',(oid,)).fetchone()
            if not row or row[0]!='confirmed': raise ValueError('confirmed order required')
            qid = self.run(c,'SELECT quote_id FROM order_results WHERE id=?',(oid,)).fetchone()[0]
            _,cart,_,result,_ = self.get_quote(c,qid)
            if type(line) is not int or not 0<=line<len(cart['lines']) or type(qty) is not int or qty<=0: raise ValueError('invalid return')
            l = cart['lines'][line]; n=l['qty']; net=n*l['price']-result['line_discounts'][line]
            row=self.run(c,'SELECT qty FROM returns WHERE order_id=? AND line=?',(oid,line)).fetchone()
            prev=row[0] if row else 0
            if prev+qty>n: raise ValueError('excess return')
            refund=net*(prev+qty)//n-net*prev//n
            self.run(c,'INSERT INTO returns VALUES (?,?,?) ON CONFLICT(order_id,line) DO UPDATE SET qty=excluded.qty',(oid,line,prev+qty))
        return {'refund':refund}

    def simulate(self,rules,start,end):
        idx=RuleIndex(self.normalize(rules),0)
        with self.tx(False) as c:
            rows=self.run(c,"SELECT q.cart,q.result,o.customer,o.created,o.id FROM orders o JOIN order_results r ON o.id=r.id JOIN quotes q ON r.quote_id=q.id WHERE o.status='confirmed' AND o.created<? ORDER BY o.created,o.id",(end,)).fetchall()
        history={}; old=new=count=0
        for cart,result,customer,created,oid in rows:
            prior=history.setdefault(customer,[])
            blocked=self.eligible_rows(idx,customer,created,prior)
            draft=self.calculate(json.loads(cart),idx,blocked)
            claims=[a['rule'] for a in draft['applied'] if any(r['id']==a['rule'] and r.get('condition') for r in idx.rules)]
            prior.append(('confirmed',created,created,dump(claims)))
            if created>=start:
                count+=1; old+=json.loads(result)['total']; new+=draft['total']
        return {'orders':count,'old_total':old,'draft_total':new,'difference':new-old}
