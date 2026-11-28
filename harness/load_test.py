"""Open-loop load test: 200 quotes/s of 30-line carts, 500 active rules, all replicas.

Open loop: request i is *due* at start + i/rate whatever happened to earlier requests,
and its latency is measured from that due time, so a slow server cannot hide its
queueing delay (no coordinated omission). The client side is several processes, each
with a pool of threads on plain http.client keep-alive connections, so the generator
itself (one Python process is GIL-bound) does not become the bottleneck; a thread that
is still busy when its next request is due sends it late, and the lateness counts as
latency. Every request prices a different cart, so nothing can be served from a cache.
Half the quotes carry a known customer (eligibility read), half are anonymous.

  python -m harness.load_test [--seconds 20] [--rate 200] [--procs 4] [--threads 16]

Prints p50/p95/p99/max end-to-end latency, errors and quotes not proven optimal;
exits 1 if p95 >= 50 ms or any request failed.
"""
import argparse
import http.client
import json
import multiprocessing
import threading
import time
from urllib.parse import urlsplit

import httpx

from harness import datagen
from harness.client import REPLICAS


def percentile(sorted_values, fraction):
    return sorted_values[min(len(sorted_values) - 1, int(fraction * len(sorted_values)))]


def client_process(jobs, threads, rate, replicas, version, ready, go, start_at, out):
    """Send this process's share of requests; put [(latency ms, error or None, optimal)] on `out`.
    Waits at a barrier so every client process is up before the clock starts."""
    results = {}

    def client_thread(mine):
        connections = {}
        for i, body in mine:
            due = start + i / rate
            time.sleep(max(0.0, due - time.time()))
            target = urlsplit(replicas[i % len(replicas)])
            error, optimal = None, True
            try:
                conn = connections.get(target.netloc) or http.client.HTTPConnection(target.hostname, target.port, timeout=30)
                connections[target.netloc] = conn
                conn.request("POST", "/quotes", body=body, headers={"Content-Type": "application/json"})
                response = conn.getresponse()
                quote = json.loads(response.read())
                if response.status != 201 or quote["version"] != version or sum(quote["line_discounts"]) != quote["discount"]:
                    error = f"{response.status}: {str(quote)[:120]}"
                optimal = quote.get("optimal", True)
            except (OSError, http.client.HTTPException, ValueError) as exc:
                error = repr(exc)
                connections.pop(target.netloc, None)
            results[i] = ((time.time() - due) * 1000, error, optimal)

    pool = [threading.Thread(target=client_thread, args=(jobs[t::threads],)) for t in range(threads)]
    ready.put(True)
    go.wait()
    start = start_at.value
    for thread in pool:
        thread.start()
    for thread in pool:
        thread.join()
    out.put(list(results.values()))


def run(seconds, rate, procs, threads, replicas):
    count = seconds * rate
    items = datagen.menu()
    rules, carts = datagen.rules(items=items), datagen.carts(count=count + 1, items=items)
    customers = [f"load-{i}" for i in range(50)] + [""] * 50
    jobs = [(i, json.dumps({"cart": carts[i], "customer": customers[i % len(customers)]})) for i in range(count)]

    with httpx.Client(timeout=30) as setup:
        version = setup.post(replicas[0] + "/versions", json={"rules": rules}).json()["version"]
    # Warm-up: every worker process must compile the new version before the clock starts.
    # Each request opens a fresh connection, so the kernel spreads them over all workers.
    for url in replicas:
        for _ in range(32):
            httpx.post(url + "/quotes", json={"cart": carts[-1]}, timeout=30)

    ctx = multiprocessing.get_context("spawn")
    ready, out, go, start_at = ctx.Queue(), ctx.Queue(), ctx.Event(), ctx.Value("d", 0.0)
    workers = [ctx.Process(target=client_process,
                           args=(jobs[p::procs], threads, rate, replicas, version, ready, go, start_at, out))
               for p in range(procs)]
    for worker in workers:
        worker.start()
    for _ in workers:
        ready.get()                             # every client process is up: start the clock
    start = start_at.value = time.time() + 0.2
    go.set()
    results = [r for _ in workers for r in out.get()]
    for worker in workers:
        worker.join()
    elapsed = time.time() - start
    latencies = sorted(r[0] for r in results)
    failures = [r[1] for r in results if r[1]]
    p95 = percentile(latencies, 0.95)
    print(f"{count} quotes in {elapsed:.1f} s (offered {rate}/s) over {len(replicas)} replica endpoints, "
          f"500 rules, 30-line carts, every cart different")
    print(f"latency p50={percentile(latencies, 0.50):.1f} ms  p95={p95:.1f} ms  p99={percentile(latencies, 0.99):.1f} ms  "
          f"max={latencies[-1]:.1f} ms  errors={len(failures)}  not_optimal={sum(not r[2] for r in results)}")
    for failure in failures[:5]:
        print("  error:", failure)
    ok = p95 < 50 and not failures
    print("PASS" if ok else "FAIL", "p95 under 50 ms with no errors")
    return ok


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--seconds", type=int, default=20)
    parser.add_argument("--rate", type=int, default=200)
    parser.add_argument("--procs", type=int, default=4)
    parser.add_argument("--threads", type=int, default=16)
    args = parser.parse_args()
    raise SystemExit(0 if run(args.seconds, args.rate, args.procs, args.threads, REPLICAS) else 1)


if __name__ == "__main__":
    main()
