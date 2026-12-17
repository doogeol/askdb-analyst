"""Starting and stopping the hub's TLS listener, for the app (`web_hub`) and `askdb hub serve`.

One listener per data folder (`Hub.serve_lock`), cleanup at start and hourly, and where it listens written
into the folder so that a code can be made from another terminal. There is no plain-http path.
"""
from __future__ import annotations

import asyncio
import contextlib
import traceback

import uvicorn
from uvicorn.protocols.http.h11_impl import H11Protocol

from . import hub, hub_server, peer_tls, peer_wire, ports

CLEANUP_EVERY = 3600
CONNECTIONS, CONNECTION_SECONDS = 64, 900  # a slow upload of a large package may take a while


class _Protocol(H11Protocol):
    """A bound on open connections and on how long one may stay."""

    def connection_made(self, transport):
        super().connection_made(transport)
        if len(self.connections) > CONNECTIONS:
            transport.abort()
            return
        self._limit = self.loop.call_later(CONNECTION_SECONDS, transport.abort)

    def connection_lost(self, exc):
        timer = getattr(self, "_limit", None)
        if timer:
            timer.cancel()
        super().connection_lost(exc)


class _Server(uvicorn.Server):
    @contextlib.contextmanager
    def capture_signals(self):  # Ctrl+C belongs to the caller
        yield


class Runner:
    def __init__(self):
        self.server = self.task = self.cleaner = self.store = self.lock = None
        self.address: str | None = None
        self.port: int | None = None
        self.host, self.ips = "", []

    @property
    def running(self) -> bool:
        return self.task is not None and not self.task.done()

    async def start(self, store: hub.Hub, address: str, port: int | None = None) -> None:
        """Listen for `store`'s folder on `address` (an IP or "all"); a busy port takes the next free one."""
        address = hub.check_address(address)
        await self.stop()
        lock = store.serve_lock()
        lock.__enter__()  # `HubError("busy")` when another process serves this folder
        sock = None
        try:
            identity = await asyncio.to_thread(store.identity)
            context = peer_tls.server_context(*store.tls_files())
            preferred = port or store.intent()["port"] or ports.HUB
            sock = ports.bind("0.0.0.0" if address == hub.ALL else address, preferred, reuse=True)
            self.host, self.ips = hub.host_name(address), hub.shown_ips(address)
            allowed = set(self.ips) | {"127.0.0.1"} if address == hub.ALL else {address}
            me = hub_server.Me(peer_tls.cert_sha256(identity), peer_tls.sign_key(identity),
                               peer_tls.public_key(identity),
                               lambda: peer_wire.pack_addresses(self.host, self.ips), allowed)
            config = uvicorn.Config(hub_server.make_app(store, me), http=_Protocol, ws="none", lifespan="off",
                                    access_log=False, log_config=None, server_header=False, date_header=True,
                                    proxy_headers=False, limit_concurrency=64, timeout_keep_alive=5,
                                    timeout_graceful_shutdown=1, h11_max_incomplete_event_size=16 * 1024)
            config.load()
            config.ssl = context
            self.server, self.port = _Server(config), sock.getsockname()[1]
            self.task = asyncio.create_task(self.server.serve(sockets=[sock]))
            while not self.server.started and not self.task.done():
                await asyncio.sleep(0.01)
            if self.task.done():
                raise OSError("the listener ended while starting")
        except BaseException:
            if sock is not None:
                sock.close()
            self.server = self.task = self.port = None
            lock.__exit__(None, None, None)
            raise
        self.store, self.lock, self.address = store, lock, address
        store.set_listening({"address": address, "port": self.port, "host": self.host, "ips": self.ips})
        store.log("", "start")
        self.cleaner = asyncio.create_task(self._clean())

    async def _clean(self) -> None:
        while True:
            try:
                await asyncio.to_thread(self.store.cleanup)
            except Exception:
                traceback.print_exc()
            await asyncio.sleep(CLEANUP_EVERY)

    async def stop(self) -> None:
        server, task, cleaner, lock, store = self.server, self.task, self.cleaner, self.lock, self.store
        self.server = self.task = self.cleaner = self.lock = self.store = self.port = self.address = None
        if cleaner is not None:
            cleaner.cancel()
        if task is not None:
            server.should_exit = True
            for connection in list(server.server_state.connections):
                connection.transport.abort()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(task, 5)
        if store is not None:
            with contextlib.suppress(Exception):
                store.set_listening(None)
                store.log("", "stop")
        if lock is not None:
            lock.__exit__(None, None, None)
