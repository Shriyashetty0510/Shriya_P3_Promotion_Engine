"""Small HTTP helpers shared by the live harness scripts.

Replicas come from $REPLICAS (comma separated), default http://127.0.0.1:8001,http://127.0.0.1:8002
(the two API containers of compose.yaml). 127.0.0.1 rather than localhost: on Windows,
"localhost" tries IPv6 first and each new connection can stall ~2 s before falling back.
Requests alternate between replicas, the way two branches' tills would hit different
instances behind a load balancer.
"""
import os
import time

import httpx

REPLICAS = os.environ.get("REPLICAS", "http://127.0.0.1:8001,http://127.0.0.1:8002").split(",")


class Api:
    def __init__(self, replicas=REPLICAS, timeout=30):
        self.replicas = replicas
        self.http = httpx.Client(timeout=timeout)
        self.wait_until_healthy()

    def wait_until_healthy(self, seconds=90):
        deadline = time.time() + seconds
        for url in self.replicas:
            while True:
                try:
                    if self.http.get(url + "/health").status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                if time.time() > deadline:
                    raise SystemExit(f"replica {url} is not healthy")
                time.sleep(1)

    def url(self, i):
        return self.replicas[i % len(self.replicas)]

    def post(self, i, path, body=None, expect=(200, 201)):
        response = self.http.post(self.url(i) + path, json=body)
        if response.status_code not in expect:
            raise AssertionError(f"POST {path} -> {response.status_code}: {response.text[:300]}")
        return response.json()

    def get(self, i, path, expect=(200,)):
        response = self.http.get(self.url(i) + path)
        if response.status_code not in expect:
            raise AssertionError(f"GET {path} -> {response.status_code}: {response.text[:300]}")
        return response.json()

    def publish(self, rules, replica=0):
        return self.post(replica, "/versions", {"rules": rules})["version"]


def fingerprint(quote):
    """The pricing part of a quote: everything except per-request ids and replay flags."""
    return {k: v for k, v in quote.items() if k not in ("quote_id", "matches", "customer")}
