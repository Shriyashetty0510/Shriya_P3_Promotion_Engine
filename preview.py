"""Read-only pricing snapshot. Refresh off request path; never claims an offer."""
import threading
import time
import logging

class Preview:
    def __init__(self,store):
        self.store=store; self.state=None; self.stop=threading.Event()
    def refresh(self):
        with self.store.tx(False) as c:
            idx=self.store.snapshot(c)
            rows=self.store.run(c,'SELECT customer,status,created,expires,claims FROM orders WHERE status IN (\'confirmed\',\'reserved\')').fetchall()
        history={}
        for customer,*row in rows: history.setdefault(customer,[]).append(row)
        self.state=(idx,history,time.monotonic())
    def run(self):
        while not self.stop.is_set():
            #try: self.refresh()
            #except Exception: pass  # stale snapshots rejected below
            #self.stop.wait(.1)
            try:
                    self.refresh()
            except Exception:
                    logging.exception("Pricing snapshot refresh failed")
            self.stop.wait(.1)
    def price(self,cart,customer='',now=None,version=None):
        state=self.state
        if state is None or time.monotonic()-state[2]>2: raise RuntimeError('pricing snapshot unavailable or stale')
        idx,history,_=state
        if version is not None and idx.version != version: raise RuntimeError('requested version not loaded')
        blocked=self.store.eligible_rows(idx,customer,int(time.time() if now is None else now),history.get(customer,[]))
        return self.store.calculate(cart,idx,blocked)

    def coordinated_price(self, cart, customer='', version=None):
        # Authoritative active pointer is read once; optimisation runs outside transaction.
        # Explicit historical versions are not accepted by the active preview endpoint.
        now = int(time.time())
        with self.store.tx(False) as c:
            idx = self.store.snapshot(c)
            if version is not None and idx.version != version:
                raise RuntimeError('requested version is not active')
            blocked = self.store.eligible(c, idx, customer, now)
        return self.store.calculate(cart, idx, blocked)
