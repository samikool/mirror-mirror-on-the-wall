"""Bounded HTTP retries and process-wide, per-host server cooldowns.

All clients share what is known of a host, including redirects and streaming
downloads: when it may be asked again (`Retry-After`, a backoff), and whether
it answers at all. A host that asks for a long pause, or has answered nothing
for a while, is given up: every request to it fails at once, so that one bad
host costs a sync minutes and not days. Now and then one request is let
through, to see whether it is back.
"""
import contextlib
import contextvars
import json
import logging
import math
import random
import re
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from email.utils import parsedate_to_datetime

import httpx

from mmw.core import net

log = logging.getLogger(__name__)
ATTEMPTS = 4
BACKOFF = 1.0
RATE_LIMIT_WAIT = 60.0
LONGEST_PAUSE = 300.0       # a longer pause isn't waited for: what needs the host fails for now
UNREACHABLE_AFTER = 20.0    # a host that never answered is given up after this long…
LOST_AFTER = 120.0          # …and one that did after this long
ASK_AGAIN = 60.0            # a host given up is asked again this often, by one request
_FEWEST_FAILURES = 4        # in a row, before a host is given up
_stop_event = net.stop_signal
_patient = contextvars.ContextVar("http_patient", default=True)
_executor = contextvars.ContextVar("http_executor", default=None)


class HostUnavailable(httpx.TransportError):
    """A host mmw has given up on for now; the request wasn't made."""


class HostPaused(httpx.TransportError):
    """The host has asked for a pause, and this caller waits elsewhere
    (`request_scope(patient=False)`); the request wasn't made."""

    def __init__(self, host: str, seconds: float):
        super().__init__(f"{_named(host)} asks to wait {seconds:.0f} s")
        self.host, self.seconds = host, seconds


@contextlib.contextmanager
def request_scope(stop_event=None, *, patient: bool | None = None, within: float | None = None):
    """How requests made in here behave: they end when `stop_event` is set
    (None: an enclosing scope's goes on counting), raise `HostPaused` instead
    of waiting when not `patient`, and all end `within` so many seconds."""
    set_ = []
    if stop_event is not None:
        set_.append((_stop_event, _stop_event.set(stop_event)))
    if patient is not None:
        set_.append((_patient, _patient.set(patient)))
    if within is not None:
        set_.append((net.deadline, net.deadline.set(time.monotonic() + within)))
    try:
        yield
    finally:
        for var, token in reversed(set_):
            var.reset(token)


def pause(seconds: float) -> None:
    """`time.sleep` that a stop ends (InterruptedError), its place lent."""
    net.check_stop()
    if _stop_event.get() is None:
        time.sleep(seconds)
        return
    until = time.monotonic() + seconds
    with lending():
        while (left := until - time.monotonic()) > 0:
            time.sleep(min(left, net.POLL))
            net.check_stop()


class NetworkExecutor(ThreadPoolExecutor):
    """`places` tasks at work at once. One that only waits for a host lends
    its place meanwhile (`lending`), so a host that asks for a pause doesn't
    hold up what the others have."""
    _MOST_LENT = 64

    def __init__(self, places: int):
        super().__init__(max_workers=places, thread_name_prefix="mmw-sync")
        self._places = threading.Semaphore(places)
        self._lent, self._lent_lock = 0, threading.Lock()

    def submit(self, fn, /, *args, **kwargs):
        return super().submit(self._placed, fn, args, kwargs)

    def _placed(self, fn, args, kwargs):
        with self._places:
            token = _executor.set(self)
            try:
                return fn(*args, **kwargs)
            finally:
                _executor.reset(token)

    @contextlib.contextmanager
    def lend(self):
        with self._lent_lock:
            if room := self._lent < self._MOST_LENT:
                self._lent += 1
                self._max_workers += 1          # a thread for whoever takes the place
        if not room:
            yield
            return
        self._places.release()
        try:
            with contextlib.suppress(RuntimeError):         # shut down: nobody will
                super().submit(int)             # (threads are only started by a submit)
            yield
        finally:
            self._places.acquire()
            with self._lent_lock:
                self._lent -= 1
                self._max_workers -= 1


def lending():
    """While a task only waits: its place in the `NetworkExecutor` it runs in,
    if it does, is another's."""
    executor = _executor.get()
    return executor.lend() if executor is not None else contextlib.nullcontext()


def retry_after(headers) -> float | None:
    """Seconds remaining, as the server says it."""
    value = headers.get("retry-after")
    if value is None:
        return None
    try:
        value = value.strip()
        if value.isascii() and value.isdigit():
            delay = float(value)
        else:
            date = parsedate_to_datetime(value)
            if date.tzinfo is None:
                return None
            delay = date.timestamp() - time.time()
        return max(0.0, delay) if math.isfinite(delay) else None
    except (ValueError, TypeError, OverflowError):
        return None


UNTRUSTED = "its certificate isn't trusted"
NOT_HTTPS = "it doesn't speak https there"


def network_error(error: BaseException) -> str:
    """What went wrong with a connection, for a person: httpx's own words are
    a class name, or an errno."""
    text = str(error).strip()
    if isinstance(error, (HostUnavailable, HostPaused, InterruptedError)):
        return text
    if isinstance(error, httpx.HTTPStatusError):
        return f"http {error.response.status_code}"
    cause = error
    while cause is not None and not isinstance(cause, socket.gaierror):
        cause = cause.__cause__ or cause.__context__
    if cause is not None or re.search(r"Name or service not known|nodename nor servname|name resolution|No address assoc", text):
        temporary = cause is not None and cause.errno == socket.EAI_AGAIN or "emporary failure" in text
        return "DNS didn't answer" if temporary else "DNS doesn't know its name"
    if m := re.search(r"certificate verify failed: ([^(]*)", text):
        return f"{UNTRUSTED} ({m[1].strip()})"
    if re.search(r"WRONG_VERSION_NUMBER|RECORD_LAYER_FAILURE|UNEXPECTED_MESSAGE|HTTP_REQUEST", text):
        return NOT_HTTPS
    if isinstance(error, httpx.TransportError):
        detail = re.sub(r"^\[Errno -?\d+\]\s*", "", text)
        detail = detail[:1].lower() + detail[1:]
        if isinstance(error, httpx.ConnectError):
            return detail or "no connection"
        if isinstance(error, httpx.TimeoutException):
            return detail if detail and not detail.startswith("timed out") else "it took too long to answer"
        return detail or "the connection broke"
    return text or type(error).__name__


def host_of(url) -> str:
    """What pauses and failures are kept by: `https://host`, with its port
    when that isn't the usual one. (A port that is closed says nothing of
    the host's other one.)"""
    url = httpx.URL(url)
    return f"{url.scheme}://{url.host}" + ("" if url.port is None else f":{url.port}")


def _named(host: str) -> str:
    return host.partition("://")[2] or host


def _clock(seconds: float) -> str:
    """The time of day in `seconds`, with its date when that isn't today."""
    then, now = time.localtime(time.time() + seconds), time.localtime(time.time())
    return time.strftime("%H:%M" if then[:3] == now[:3] else "%Y-%m-%d %H:%M", then)


def is_web_page(body: bytes) -> bool:
    """HTML: what a hotel's or a company's login page answers for any file."""
    return body[:1024].removeprefix(b"\xef\xbb\xbf").lstrip()[:15].lower().startswith((b"<!doctype html", b"<html"))


def json_answer(body: bytes):
    """`body` parsed. ValueError, for a person, when it isn't JSON."""
    try:
        return json.loads(body)
    except ValueError:
        raise ValueError("a web page came instead of the answer" if is_web_page(body)
                         else "the answer isn't JSON") from None


@dataclass
class _Host:
    until: float = 0.0              # not asked before this
    since: float | None = None      # failing since; None: its last answer was one
    last: float = 0.0               # the last failure
    failures: int = 0               # in a row
    answered: bool = False          # ever
    why: str = ""
    given_up: bool = False
    ask_at: float = 0.0             # given up: when one request may try again


class HostCooldowns:
    def __init__(self):
        self._lock = threading.Lock()
        self._hosts: dict[str, _Host] = {}

    def _of(self, host: str) -> _Host:
        return self._hosts.setdefault(host, _Host())

    def defer(self, host: str, seconds: float) -> None:
        with self._lock:
            h = self._of(host)
            h.until = max(h.until, time.monotonic() + seconds)

    def forgive(self) -> None:
        """A new run: hosts given up on are asked as if for the first time.
        (A pause a server asked for still holds.)"""
        with self._lock:
            self._hosts = {name: _Host(until=h.until) for name, h in self._hosts.items() if h.until > time.monotonic()}

    def answered(self, host: str) -> None:
        with self._lock:
            h = self._of(host)
            h.since, h.failures, h.given_up, h.answered, h.why = None, 0, False, True, ""

    def failed(self, host: str, why: str, *, asked: bool = False, final: bool = False) -> None:
        """One more request in a row that got nothing. `asked`: the host says
        when to come back, which it may do for a while. `final`: asking again
        gives the same."""
        with self._lock:
            h, now = self._of(host), time.monotonic()
            if h.since is None or now - h.last > LOST_AFTER + LONGEST_PAUSE:
                h.since, h.failures = now, 0
            h.last, h.failures, h.why = now, h.failures + 1, why
            patience = LONGEST_PAUSE if asked else LOST_AFTER if h.answered else UNREACHABLE_AFTER
            if (final or h.failures >= _FEWEST_FAILURES and now - h.since >= patience) and not h.given_up:
                h.given_up = True
                log.warning("%s doesn't answer (%s); what needs it fails for now", _named(host), why)
            if h.given_up:
                h.ask_at = now + ASK_AGAIN

    def _refusal(self, host: str, ask: bool) -> str | None:
        h, now = self._hosts.get(host), time.monotonic()
        if h is None:
            return None
        if h.until - now > LONGEST_PAUSE:
            return f"{_named(host)} asks not to be asked before {_clock(h.until - now)}"
        if h.given_up:
            if now >= h.ask_at:
                if ask:
                    h.ask_at = now + ASK_AGAIN              # this caller's request finds out
                return None
            return f"{_named(host)} doesn't answer ({h.why})"
        return None

    def refusal(self, host: str) -> str | None:
        """Why the host wouldn't be asked now; None: it would be."""
        with self._lock:
            return self._refusal(host, ask=False)

    def pausing(self, host: str) -> float:
        """Seconds of a pause worth waiting for (0: none, or see `refusal`)."""
        with self._lock:
            h = self._hosts.get(host)
            left = h.until - time.monotonic() if h is not None else 0.0
            return left if 0 < left <= LONGEST_PAUSE and not h.given_up else 0.0

    def wait(self, host: str) -> None:
        """Until the host may be asked. HostUnavailable: it may not be, for
        now; HostPaused: it may later, and the caller doesn't wait here."""
        lent = None
        try:
            while True:
                stop = _stop_event.get()
                if stop is not None and stop.is_set():
                    raise InterruptedError("sync stopped during HTTP cooldown")
                with self._lock:
                    if (why := self._refusal(host, ask=True)) is not None:
                        raise HostUnavailable(why)
                    h = self._hosts.get(host)
                    remaining = h.until - time.monotonic() if h is not None else 0.0
                if remaining <= 0:
                    return
                if not _patient.get():
                    raise HostPaused(host, remaining)
                if lent is None and remaining > 1:
                    lent = lending()
                    lent.__enter__()
                # Short slices allow cancellation and recheck extensions made by
                # other workers. Never hold the lock while sleeping. (Not
                # `stop.wait`: Python may time that by the wall clock, and one
                # set back meanwhile would stretch it by as much.)
                time.sleep(min(remaining, net.POLL))
        finally:
            if lent is not None:
                lent.__exit__(None, None, None)


COOLDOWNS = HostCooldowns()


class RetryTransport(httpx.BaseTransport):
    """`stop`: ends the waits of requests that carry no stop of their own."""

    def __init__(self, inner: httpx.BaseTransport, *, cooldowns=None, stop=None):
        self.inner = inner
        self._cooldowns = cooldowns
        self._stop = stop

    @property
    def cooldowns(self) -> HostCooldowns:
        """The process-wide table unless one was given — looked up per
        request, so a long-lived client follows a replaced table."""
        return self._cooldowns if self._cooldowns is not None else COOLDOWNS

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        with request_scope(self._stop if _stop_event.get() is None else None):
            return self._ask(request)

    def _ask(self, request: httpx.Request) -> httpx.Response:
        host, hosts = host_of(request.url), self.cooldowns
        # Only replay safe reads. Gallery POSTs keep their provider's retry
        # policy, but still participate in host cooldowns. A caller that
        # doesn't wait here counts its own attempts.
        attempts = ATTEMPTS if request.method in ("GET", "HEAD") and _patient.get() else 1
        for attempt in range(attempts):
            hosts.wait(host)
            delay = BACKOFF * 2 ** attempt * random.uniform(1.0, 1.5)
            last = attempt == attempts - 1
            try:
                response = self.inner.handle_request(request)
            except httpx.TransportError as error:
                why = network_error(error)
                refused = why == NOT_HTTPS or why.startswith(UNTRUSTED)
                hosts.failed(host, why, final=refused)
                if refused:
                    raise
                if last:
                    if not _patient.get():
                        hosts.defer(host, delay)
                    raise
                hosts.defer(host, delay)
                continue
            transient = response.status_code in (408, 429) or 500 <= response.status_code < 600
            # (Some CDNs send the header with an answer: that is no request to wait.)
            asked = retry_after(response.headers) if response.status_code >= 300 else None
            if transient:
                hosts.failed(host, f"http {response.status_code}",
                             asked=response.status_code == 429 or asked is not None)
            else:
                hosts.answered(host)
            if transient or asked is not None:
                if response.status_code == 429 and asked is None:
                    delay = max(delay, RATE_LIMIT_WAIT)
                delay = max(delay, asked or 0)
                hosts.defer(host, delay)
                if delay > LONGEST_PAUSE:
                    log.warning("HTTP %s from %s; it asks not to be asked before %s", response.status_code,
                                _named(host), _clock(delay))
                else:
                    log.warning("HTTP %s from %s; pausing host requests for %.1fs", response.status_code,
                                _named(host), delay)
            if not transient or last:
                return response
            # Release the connection before waiting; no error body is pooled
            # or handed to the package parser.
            response.close()
        raise AssertionError("unreachable")

    def close(self) -> None:
        self.inner.close()


def _connecting_soon(timeout):
    """A connection is there within `net.CONNECT_TIMEOUT` or not at all; the
    rest of `timeout` is for reading."""
    if isinstance(timeout, (int, float)) and timeout > net.CONNECT_TIMEOUT:
        return httpx.Timeout(timeout, connect=net.CONNECT_TIMEOUT)
    return timeout


def plain_client(*, stop=None, **kwargs) -> httpx.Client:
    """An httpx client whose reads end as `mmw.core.net` says; no retries."""
    if "timeout" in kwargs:
        kwargs["timeout"] = _connecting_soon(kwargs["timeout"])
    client = httpx.Client(**kwargs)
    # Test doubles that do not implement actual HTTP need no transport policy.
    if hasattr(client, "_transport"):
        for transport in (client._transport, *client._mounts.values()):
            net.install(transport, stop)
    return client


def retrying_client(*, shared: bool = False, **kwargs) -> httpx.Client:
    """Wrap every transport, including httpx's environment-proxy mounts.

    Constructing the normal Client first preserves proxies, TLS, timeouts,
    redirects, and test transports. httpx exposes transport selection through
    these internal attributes; keep the dependency isolated here.

    The client's requests end when the stop of the scope it is made in is
    set, in whatever thread they run. `shared`: not so, it outlives that scope
    (each request goes by the scope it is made in).
    """
    stop = None if shared else _stop_event.get()
    client = plain_client(stop=stop, **kwargs)
    if hasattr(client, "_transport"):
        client._transport = RetryTransport(client._transport, stop=stop)
        client._mounts = {pattern: RetryTransport(transport, stop=stop) if transport is not None else None
                          for pattern, transport in client._mounts.items()}
    return client
