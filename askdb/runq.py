"""The queue of model runs: up to `total()` at the same time over every connection (설정 › 대화 › '동시에 실행할 수',
default 20) and up to `limit(id)` on one connection.

Fair: the oldest waiting run whose connection has room goes first, so a full connection (an app at one at a
time, one that waits on a rate limit) never holds back the runs of another; one chat has one question at a time
(web.ask), so its questions go in the order they were asked. Nothing waits for a fixed time: a run waits until it
has room or it is stopped, and a stopped run leaves the queue at once. It is also the `asyncio.Semaphore` the
older callers use (`async with slots`, `acquire`, `release`, `locked`): those take one global place and no
connection's.

Priority (병렬 일꾼, askdb/subwork.py): a ticket has a priority, 0 for a person's question (the default) and
`BACKGROUND` for a call of a sub-worker or a scheduled job. A person's waiting question goes before every waiting
background call, and a background call never takes the last free place while there is more than one place, so a
question that arrives finds room or waits for at most the runs already going.

Everything here runs on the event loop; nothing is awaited between a check and the change it decides."""
from __future__ import annotations

import asyncio
import contextlib
import itertools
import time
from dataclasses import dataclass, field

BACKGROUND = 1  # the priority of a sub-worker's or a scheduled job's call
STAGGER = 0.1  # seconds between two starts of a program (a CLI child): twenty at once would land together


@dataclass(eq=False)
class Ticket:
    connection: str | None
    chat: str | None = None
    order: int = 0
    future: asyncio.Future | None = None
    granted: bool = False
    waiting_since: float = field(default_factory=time.monotonic)
    priority: int = 0  # 0: a person's question; BACKGROUND: a sub-worker's or a job's call


class RunQueue:
    def __init__(self, total, limit=None, backoff=None):
        """`total()`: places over all; `limit(id)`: places of one connection; `backoff(id)`: the epoch until which
        the connection waits on a rate limit, or None. All are read at each decision, so a changed setting counts
        from the next one."""
        self.total, self.limit, self.backoff = total, limit or (lambda _id: total()), backoff or (lambda _id: None)
        self.waiting: list[Ticket] = []
        self.running: dict = {}  # connection (None: a place of an older caller) -> how many
        self._order = itertools.count(1)
        self._timer: asyncio.TimerHandle | None = None
        self._last_start = 0.0
        self._start_lock: asyncio.Lock | None = None

    # --- what is running and waiting ---------------------------------------------------------------
    def held(self) -> int:
        return sum(self.running.values())

    def room(self, connection, priority: int = 0) -> bool:
        total = max(1, self.total())
        if self.held() >= total:
            return False
        if priority > 0 and total > 1 and self.held() >= total - 1:
            return False  # the last free place is kept for a person's question
        if connection is None:
            return True
        if self.running.get(connection, 0) >= max(1, self.limit(connection)):
            return False
        return not self.backoff(connection)

    def position(self, ticket: Ticket) -> int:
        """1 for the next to go; 0 once running. Counts what is ahead of it that it really waits for: the
        older runs of its own connection when that connection is full or waiting, else every older run."""
        if ticket.granted or ticket not in self.waiting:
            return 0
        own_full = ticket.connection is not None and (
            self.running.get(ticket.connection, 0) >= max(1, self.limit(ticket.connection))
            or self.backoff(ticket.connection))
        ahead = [t for t in self.waiting if (t.priority, t.order) < (ticket.priority, ticket.order)
                 and (not own_full or t.connection == ticket.connection)]
        return len(ahead) + 1

    def counts(self, connection) -> dict:
        return {"running": self.running.get(connection, 0),
                "waiting": sum(1 for t in self.waiting if t.connection == connection)}

    # --- taking and giving back a place --------------------------------------------------------------
    def ticket(self, connection, chat=None, priority: int = 0) -> Ticket:
        return Ticket(connection, chat, next(self._order), priority=priority)

    async def wait(self, ticket: Ticket) -> None:
        """Until `ticket` has a place. A cancel while waiting leaves the queue; a cancel that comes in the same
        moment as the place gives the place back."""
        if not self.waiting and self.room(ticket.connection, ticket.priority):
            self._take(ticket)
            return
        ticket.future = asyncio.get_running_loop().create_future()
        self.waiting.append(ticket)
        self._grant()  # an older one may be blocked while this one's connection has room
        try:
            await ticket.future
        except BaseException:
            if ticket in self.waiting:
                self.waiting.remove(ticket)
            if ticket.granted:
                self.give_back(ticket)
            else:
                self._grant()
            raise

    def give_back(self, ticket: Ticket) -> None:
        if not ticket.granted:
            if ticket in self.waiting:
                self.waiting.remove(ticket)
                self._grant()
            return
        ticket.granted = False
        n = self.running.get(ticket.connection, 0) - 1
        if n > 0:
            self.running[ticket.connection] = n
        else:
            self.running.pop(ticket.connection, None)
        self._grant()

    @contextlib.asynccontextmanager
    async def take(self, connection, chat=None, ticket: Ticket | None = None, priority: int = 0):
        ticket = ticket or self.ticket(connection, chat, priority)
        await self.wait(ticket)
        try:
            yield ticket
        finally:
            self.give_back(ticket)

    def move(self, ticket: Ticket, connection) -> None:
        """A waiting run goes on another connection ('자동 전환'); a running one keeps its place's count right."""
        if ticket.granted:
            for key, step in ((ticket.connection, -1), (connection, 1)):
                n = self.running.get(key, 0) + step
                if n > 0:
                    self.running[key] = n
                else:
                    self.running.pop(key, None)
        ticket.connection = connection
        self._grant()

    async def switch(self, ticket: Ticket, connection) -> None:
        """'자동 전환' of a run that holds a place: the old connection's place is given back and the run waits for
        one on the new connection like any other (its limit, its back-off, and older runs waiting there), keeping
        its age. A cancel while waiting leaves the queue as in `wait`."""
        if not ticket.granted:
            self.move(ticket, connection)
            return
        self.give_back(ticket)
        ticket.connection, ticket.future = connection, None
        await self.wait(ticket)

    def _take(self, ticket: Ticket) -> None:
        ticket.granted = True
        self.running[ticket.connection] = self.running.get(ticket.connection, 0) + 1

    def _grant(self) -> None:
        """Give every free place to the oldest waiting run that can use it, a person's question first."""
        soonest = None
        for ticket in sorted(self.waiting, key=lambda t: (t.priority, t.order)):
            if self.held() >= max(1, self.total()):
                break
            if ticket.future is not None and ticket.future.done():  # cancelled: its `wait` removes it
                continue
            if ticket.connection is not None and (until := self.backoff(ticket.connection)):
                soonest = until if soonest is None else min(soonest, until)
                continue
            if self.room(ticket.connection, ticket.priority):
                self.waiting.remove(ticket)
                self._take(ticket)
                ticket.future.set_result(None)
        if soonest is not None:
            self._wake_at(soonest)

    def _wake_at(self, epoch: float) -> None:
        with contextlib.suppress(RuntimeError):  # no running loop: nothing waits
            loop = asyncio.get_running_loop()
            if self._timer is not None:
                self._timer.cancel()
            self._timer = loop.call_later(max(0.05, epoch - time.time()), self._grant)

    def poke(self) -> None:
        """A setting changed (more places, a back-off ended early): look again."""
        self._grant()

    # --- starts of programs are spread out ---------------------------------------------------------
    async def stagger(self) -> None:
        """At least STAGGER seconds between two program starts, in the order they asked."""
        if self._start_lock is None:
            self._start_lock = asyncio.Lock()
        async with self._start_lock:
            wait = self._last_start + STAGGER - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
            self._last_start = time.monotonic()

    # --- the asyncio.Semaphore of the older callers: one global place, no connection's ------------------
    def locked(self) -> bool:
        return bool(self.waiting) or not self.room(None)

    async def acquire(self, priority: int = 0) -> bool:
        ticket = self.ticket(None, priority=priority)
        await self.wait(ticket)
        self._plain.append(ticket)
        return True

    def release(self) -> None:
        if self._plain:
            self.give_back(self._plain.pop(0))

    @property
    def _plain(self) -> list:
        if not hasattr(self, "_plain_list"):
            self._plain_list = []
        return self._plain_list

    async def __aenter__(self):
        await self.acquire()
        return None

    async def __aexit__(self, *_):
        self.release()
        return False
