"""The sockets under mmw's HTTP clients: a stop, a dead link and a trickle all end a read.

httpx waits for one whole timeout per read, and tries a name's addresses one
after another. Here a wait is cut into slices, so that a stop is noticed in a
quarter of a second; a connection that delivers next to nothing for a minute
is given up, though no single read of it ever times out; and IPv6 and IPv4
are tried side by side (RFC 8305), so a broken one costs no time.
"""
import collections
import contextvars
import errno
import os
import selectors
import socket
import threading
import time

import httpcore

CONNECT_TIMEOUT = 15.0          # per address, and for looking a name up
NEXT_ADDRESS = 0.3              # head start of one address over the next
SLOW_WINDOW = 60.0              # seconds of waiting…
SLOW_BYTES = 6000               # …that have to bring this much
POLL = 0.25                     # how soon a stop is noticed

stop_signal = contextvars.ContextVar("http_stop_event", default=None)
deadline = contextvars.ContextVar("http_deadline", default=None)     # a `time.monotonic()` the whole request ends at


def check_stop(stop=None) -> None:
    for event in (stop_signal.get(), stop):
        if event is not None and event.is_set():
            raise InterruptedError("stopped")


def _within(limit: float | None) -> float | None:
    """`limit` (a moment), or the request's own deadline when that is sooner."""
    whole = deadline.get()
    return whole if limit is None else limit if whole is None else min(limit, whole)


def _left(limit: float | None, now: float) -> float:
    return POLL if limit is None else max(0.0, min(POLL, limit - now))


def _abandonable(fn, stop, timeout: float | None, what: str):
    """`fn()` in a thread of its own, left behind on a stop or a timeout: a
    name lookup and a TLS handshake can't be cut into slices."""
    done, out = threading.Event(), {}

    def run():
        try:
            out["value"] = fn()
        except BaseException as e:  # noqa: BLE001 — raised again below
            out["error"] = e
        done.set()
    threading.Thread(target=run, daemon=True, name="mmw-net").start()
    limit = _within(None if timeout is None else time.monotonic() + timeout)
    while not done.wait(_left(limit, time.monotonic())):
        check_stop(stop)
        if limit is not None and time.monotonic() >= limit:
            raise httpcore.ConnectTimeout(what)
    if "error" in out:
        raise out["error"]
    return out["value"]


def _in_turn(infos: list) -> collections.deque:
    """IPv6 and IPv4 alternating, the family the system prefers first."""
    first = [i for i in infos if i[0] == infos[0][0]]
    other = [i for i in infos if i[0] != infos[0][0]]
    out = collections.deque()
    for n in range(max(len(first), len(other))):
        out.extend(group[n] for group in (first, other) if n < len(group))
    return out


def connect(host: str, port: int, timeout: float | None, local_address: str | None = None, stop=None) -> socket.socket:
    """A connected socket to the address of `host` that answers first."""
    infos = _abandonable(lambda: socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM), stop, timeout,
                         f"looking up {host} took too long")
    if not infos:
        raise OSError(f"{host} has no address")
    queue, pending, last = _in_turn(infos), {}, None
    start_next = time.monotonic()
    whole = _within(None)
    with selectors.DefaultSelector() as selector:
        try:
            while queue or pending:
                check_stop(stop)
                now = time.monotonic()
                if whole is not None and now >= whole:
                    raise TimeoutError("no connection in time")
                if queue and (now >= start_next or not pending):
                    family, kind, proto, _name, address = queue.popleft()
                    start_next = now + NEXT_ADDRESS
                    try:
                        sock = socket.socket(family, kind, proto)
                    except OSError as e:                    # a family this machine doesn't have
                        last = e
                        continue
                    try:
                        sock.setblocking(False)
                        if local_address is not None:
                            sock.bind((local_address, 0))
                        code = sock.connect_ex(address)
                        if code not in (0, errno.EINPROGRESS, errno.EWOULDBLOCK):
                            raise _os_error(code)
                        selector.register(sock, selectors.EVENT_WRITE)
                    except OSError as e:
                        sock.close()
                        last = e
                        continue
                    pending[sock] = None if timeout is None else now + timeout
                until = min([POLL, *([max(0.0, start_next - now)] if queue else [])])
                for key, _events in selector.select(until):
                    sock = key.fileobj
                    selector.unregister(sock)
                    del pending[sock]
                    code = sock.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
                    if code == 0:
                        return sock
                    sock.close()
                    last, start_next = _os_error(code), 0.0
                now = time.monotonic()
                for sock in [s for s, limit in pending.items() if limit is not None and now >= limit]:
                    selector.unregister(sock)
                    del pending[sock]
                    sock.close()
                    last = TimeoutError(f"no connection within {timeout:.0f} s")
            raise last if last is not None else OSError(f"no connection to {host}")
        finally:
            for sock in pending:                            # the slower ones (not the one returned)
                sock.close()


def _os_error(code: int) -> OSError:
    return OSError(code, os.strerror(code))


class Stream(httpcore.NetworkStream):
    def __init__(self, inner, stop=None):
        self._inner, self._stop = inner, stop
        self._answering = False                 # has the answer to the last request begun?
        self._waited, self._came = 0.0, 0

    def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        limit = _within(None if timeout is None else time.monotonic() + timeout)
        while True:
            check_stop(self._stop)
            began = time.monotonic()
            data = None
            try:
                data = self._inner.read(max_bytes, _left(limit, began) or 0.001)
            except httpcore.ReadTimeout:
                pass
            now = time.monotonic()
            self._pace(now - began, len(data) if data else 0)
            if data is not None:
                return data
            if limit is not None and now >= limit:
                raise httpcore.ReadTimeout("nothing came" + (f" for {timeout:.0f} s" if timeout else " in time"))

    def _pace(self, waited: float, came: int) -> None:
        """A server may think before it answers (the read timeout sees to
        that); once it answers, a minute has to bring something worth having."""
        self._answering = self._answering or came > 0
        if not self._answering:
            return
        self._waited += waited
        self._came += came
        if self._came >= SLOW_BYTES:
            self._waited, self._came = 0.0, 0
        elif self._waited >= SLOW_WINDOW:
            raise httpcore.ReadTimeout(f"only {self._came:,} bytes in {SLOW_WINDOW:.0f} s")

    def write(self, buffer: bytes, timeout: float | None = None) -> None:
        check_stop(self._stop)
        self._answering, self._waited, self._came = False, 0.0, 0
        self._inner.write(buffer, timeout)

    def close(self) -> None:
        self._inner.close()

    def start_tls(self, ssl_context, server_hostname=None, timeout=None):
        try:
            inner = _abandonable(lambda: self._inner.start_tls(ssl_context, server_hostname, timeout), self._stop, timeout,
                                 "the TLS handshake took too long")
        except (InterruptedError, httpcore.ConnectTimeout):
            sock = self._inner.get_extra_info("socket")
            try:
                sock.shutdown(socket.SHUT_RDWR)             # ends the handshake left behind
            except (OSError, AttributeError):
                pass
            raise
        return Stream(inner, self._stop)

    def get_extra_info(self, info: str):
        return self._inner.get_extra_info(info)


class Backend(httpcore.SyncBackend):
    """`stop`: ends this client's requests in every thread, also ones that
    carry no stop signal of their own (a provider's worker threads)."""

    def __init__(self, stop=None):
        self.stop = stop

    def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        from httpcore._backends.sync import SyncStream
        try:
            sock = connect(host, port, timeout, local_address, self.stop)
        except TimeoutError as e:
            raise httpcore.ConnectTimeout(str(e)) from e
        except InterruptedError:
            raise
        except OSError as e:
            raise httpcore.ConnectError(str(e)) from e
        for option in socket_options or ():
            sock.setsockopt(*option)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        return Stream(SyncStream(sock), self.stop)


def install(transport, stop=None) -> None:
    """Put `Backend` under an httpx transport. httpx offers no way to pass
    one; a transport without a connection pool (a test's) is left alone."""
    pool = getattr(transport, "_pool", None)
    if hasattr(pool, "_network_backend"):
        pool._network_backend = Backend(stop)
