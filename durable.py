"""Group commits: acknowledge only after the shared database commits."""
from concurrent.futures import Future
from queue import Queue, Empty
from threading import Thread
from time import monotonic

class QuoteWriter:
    def __init__(self, store):
        self.store = store
        self.queue = Queue(maxsize=2048)
        self.thread = Thread(target=self.run, daemon=True)
        self.thread.start()

    def save(self, row):
        future = Future()
        self.queue.put((row, future), timeout=5)
        future.result()

    def run(self):
        while True:
            batch = [self.queue.get()]
            deadline = monotonic() + .003
            while len(batch) < 64:
                try:
                    batch.append(self.queue.get(timeout=max(0, deadline-monotonic())))
                except Empty:
                    break
            try:
                with self.store.tx() as c:
                    sql = 'INSERT INTO quotes VALUES (?,?,?,?,?,?,?)'
                    rows = [row for row, _ in batch]
                    if self.store.pg:
                        with c.cursor() as cur:
                            cur.executemany(sql.replace('?', '%s'), rows)
                    else:
                        c.executemany(sql, rows)
            except Exception as exc:
                for _, f in batch: f.set_exception(exc)
            else:
                for _, f in batch: f.set_result(None)
