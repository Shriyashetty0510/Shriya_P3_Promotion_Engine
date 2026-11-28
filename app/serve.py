"""Start one replica: WEB_CONCURRENCY uvicorn worker processes, each with its OWN listening
socket on the same port (SO_REUSEPORT, Linux).

`uvicorn --workers` shares one socket between its workers: whichever worker wins each
accept gets the connection, and long-lived keep-alive connections (tills, the load
generator) pile up on one worker. Measured: one of four workers served ~55% of a replica's
quotes and queued while the other three idled. With a socket per worker the kernel spreads
new connections across the workers instead.

  python -m app.serve          (the container's command; on Windows run uvicorn directly)
"""
import multiprocessing
import multiprocessing.connection
import os
import signal
import socket
import sys

import uvicorn


def serve(port):
    """One worker process: its own SO_REUSEPORT socket, one uvicorn server on it."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
    sock.bind(("0.0.0.0", port))
    uvicorn.Server(uvicorn.Config("app.api:app", access_log=False)).run(sockets=[sock])


def main():
    port = int(os.environ.get("PORT", 8000))
    context = multiprocessing.get_context("spawn")
    workers = [context.Process(target=serve, args=(port,)) for _ in range(int(os.environ.get("WEB_CONCURRENCY", 4)))]
    for worker in workers:
        worker.start()

    asked_to_stop = []

    def stop_workers():
        for worker in workers:
            if worker.is_alive():
                worker.terminate()              # SIGTERM: uvicorn drains and shuts down cleanly

    def on_signal(*_):
        asked_to_stop.append(True)
        stop_workers()

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)
    multiprocessing.connection.wait([w.sentinel for w in workers])   # returns when any worker exits
    stop_workers()
    for worker in workers:
        worker.join()
    sys.exit(0 if asked_to_stop else 1)         # a worker died on its own: let Docker restart us


if __name__ == "__main__":
    main()
