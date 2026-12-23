"""Audit round 3, group E: a stop, a slow link, a host that is down, and answers that aren't the file."""
import asyncio
import contextlib
import hashlib
import http.server
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from mmw.core import config, discover, downloader, net
from mmw.core import http as mhttp
from mmw.core.format import Speed
from mmw.core.history import UnitHistory
from mmw.core.pool import KIND_META, Pool
from mmw.core.resolve import resolve_sources
from mmw.core.sync_engine import KeySyncCoordinator, sync_mirror
from mmw.providers import get_provider
from mmw.providers.base import MetadataFile, PackageInfo

PAGE = b'<!DOCTYPE html><html><body><a href="login/">Log in</a></body></html>'


@pytest.fixture(autouse=True)
def _own_state(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))


class Server:
    """Answers `routes[path](handler)`, or a static body with Range; 404 for the rest."""

    def __init__(self, addr="127.0.0.1"):
        self.routes, self.asked, me = {}, [], self

        class H(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_a):
                pass

            def do_GET(self):
                me.asked.append((self.path, self.headers.get("Range")))
                route = me.routes.get(self.path)
                with contextlib.suppress(OSError):
                    route(self) if callable(route) else self.reply(404 if route is None else 200, route or b"")

            def reply(self, status, body=b"", **headers):
                self.send_response(status)
                for k, v in headers.items():
                    self.send_header(k.replace("_", "-"), v)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def head(self, length, status=200, **headers):
                self.send_response(status)
                for k, v in headers.items():
                    self.send_header(k.replace("_", "-"), v)
                self.send_header("Content-Length", str(length))
                self.end_headers()
        self.httpd = http.server.ThreadingHTTPServer((addr, 0), H)
        self.httpd.daemon_threads = True
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.url = f"http://{addr}:{self.httpd.server_address[1]}"

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def servers():
    made = []

    def make(addr="127.0.0.1"):
        made.append(Server(addr))
        return made[-1]
    yield make
    for s in made:
        s.close()


@pytest.fixture
def up(servers):
    return servers()


def stalls(after=b""):
    """A file that begins, and then nothing more comes."""
    def route(h):
        h.head(10_000_000)
        h.wfile.write(after)
        time.sleep(60)
    return route


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# ── the sockets ─────────────────────────────────────────────────────────────

def _stopped_in(fn, stop, after=0.3):
    threading.Timer(after, stop.set).start()
    began = time.monotonic()
    with pytest.raises(InterruptedError):
        fn()
    return time.monotonic() - began


def test_a_stop_ends_a_request_that_waits(up):
    up.routes["/a"] = stalls(b"x")
    stop = threading.Event()
    with mhttp.request_scope(stop), mhttp.retrying_client(timeout=60) as client:
        assert _stopped_in(lambda: client.get(up.url + "/a"), stop) < 3


def test_a_stop_reaches_the_threads_a_provider_makes(up):
    up.routes["/a"] = stalls()
    stop = threading.Event()
    with mhttp.request_scope(stop):
        client = mhttp.retrying_client(timeout=60)
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(1) as ex:
        assert _stopped_in(lambda: ex.submit(client.get, up.url + "/a").result(), stop) < 3


def test_a_client_shared_by_runs_doesnt_keep_an_old_stop(up):
    up.routes["/a"] = b"here"
    stop = threading.Event()
    with mhttp.request_scope(stop):
        client = mhttp.retrying_client(shared=True)
    stop.set()
    assert client.get(up.url + "/a").content == b"here"


def test_a_trickle_is_given_up_though_no_read_times_out(up, monkeypatch):
    monkeypatch.setattr(net, "SLOW_WINDOW", 0.5)
    monkeypatch.setattr(net, "POLL", 0.05)

    def drips(h):
        h.head(10_000)
        for _ in range(100):
            h.wfile.write(b"x")
            time.sleep(0.1)
    up.routes["/a"] = drips
    with mhttp.plain_client(timeout=30) as client, pytest.raises(httpx.ReadTimeout, match="only .* bytes in"):
        client.get(up.url + "/a")


def test_a_server_may_think_longer_than_the_slow_window_before_it_answers(up, monkeypatch):
    monkeypatch.setattr(net, "SLOW_WINDOW", 0.2)
    monkeypatch.setattr(net, "POLL", 0.05)
    up.routes["/a"] = lambda h: (time.sleep(0.6), h.reply(200, b"well"))
    with mhttp.plain_client(timeout=30) as client:
        assert client.get(up.url + "/a").content == b"well"


def test_an_address_that_swallows_packets_costs_no_time(up, monkeypatch):
    """Broken IPv6: its packets vanish. The other address is tried beside it."""
    hole = socket.create_server(("127.0.0.9", 0), backlog=0)
    fill = [socket.socket() for _ in range(3)]
    for s in fill:
        s.setblocking(False)
        s.connect_ex(hole.getsockname())
    port = up.httpd.server_address[1]
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", hole.getsockname()),
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port))])
    began = time.monotonic()
    net.connect("two.test", port, 30).close()
    assert time.monotonic() - began < 3
    for s in (*fill, hole):
        s.close()


def test_ipv6_and_ipv4_take_turns():
    six, four = (socket.AF_INET6, "6"), (socket.AF_INET, "4")
    assert list(net._in_turn([six, six, four, four])) == [six, four, six, four]


def test_the_backend_is_under_every_client():
    """httpx has no way to pass one: this says when an update of it moves the place."""
    with mhttp.retrying_client() as client:
        assert isinstance(client._transport.inner._pool._network_backend, net.Backend)


def test_the_update_check_has_one_limit_for_the_whole_answer(up, monkeypatch):
    from mmw.core import update

    def drips(h):
        h.head(1000)
        for _ in range(100):
            h.wfile.write(b" ")
            time.sleep(0.2)
    up.routes["/json"] = drips
    monkeypatch.setattr(update, "PYPI_JSON", up.url + "/json")
    began = time.monotonic()
    assert update.newest_release(timeout=0.7, current="1.0") is None
    assert time.monotonic() - began < 4


# ── hosts ───────────────────────────────────────────────────────────────────

@pytest.fixture
def clock(monkeypatch):
    now = SimpleNamespace(at=1000.0)
    monkeypatch.setattr(mhttp.time, "monotonic", lambda: now.at)
    monkeypatch.setattr(mhttp.time, "sleep", lambda s: setattr(now, "at", now.at + s))
    monkeypatch.setattr(mhttp.random, "uniform", lambda a, b: 1.0)
    monkeypatch.setattr(mhttp, "BACKOFF", 1.0)
    monkeypatch.setattr(mhttp, "COOLDOWNS", mhttp.HostCooldowns())
    return now


def _client(answer):
    return mhttp.retrying_client(transport=httpx.MockTransport(answer), trust_env=False)


def test_retry_after_on_a_good_answer_is_no_pause(clock):
    with _client(lambda r: httpx.Response(200, headers={"Retry-After": "3600"})) as client:
        client.get("https://a.test/1")
        client.get("https://a.test/2")
    assert clock.at == 1000


def test_a_long_pause_fails_what_needs_the_host_and_says_until_when(clock):
    asked = []

    def answer(request):
        asked.append(request.url.host)
        return httpx.Response(503, headers={"Retry-After": "3600"}) if request.url.host == "a.test" else httpx.Response(200)
    with _client(answer) as client:
        for _ in range(3):
            with pytest.raises(mhttp.HostUnavailable, match=r"a\.test asks not to be asked before \d\d"):
                client.get("https://a.test/1")
        assert client.get("https://b.test/1").status_code == 200
    assert asked == ["a.test", "b.test"] and clock.at == 1000


def _refuses(request):
    raise httpx.ConnectError("[Errno 111] Connection refused", request=request)


def test_a_host_that_is_down_is_given_up_then_asked_now_and_then(clock):
    asked = []

    def answer(request):
        asked.append(clock.at)
        return _refuses(request) if clock.at < 1200 else httpx.Response(200)
    with _client(answer) as client:
        def ask():
            try:
                return client.get("https://a.test/f").status_code
            except httpx.TransportError as e:
                return str(e)
        while "doesn't answer" not in str(said := ask()):
            assert clock.at < 1100
        assert said == "a.test doesn't answer (connection refused)"
        before, count = clock.at, len(asked)
        assert all("doesn't answer" in ask() for _ in range(1000))
        assert clock.at == before and len(asked) == count
        clock.at += mhttp.ASK_AGAIN                     # one request looks; it is still down
        ask(), ask()
        assert len(asked) == count + 1
        clock.at = 1300                                 # back
        assert ask() == 200 and ask() == 200


def test_a_host_that_worked_gets_longer(clock):
    up = [True]
    with _client(lambda r: httpx.Response(200) if up[0] else _refuses(r)) as client:
        client.get("https://a.test/f")
        up[0], began = False, clock.at
        with pytest.raises(mhttp.HostUnavailable):
            while True:
                with contextlib.suppress(httpx.ConnectError):
                    client.get("https://a.test/f")
    assert clock.at - began >= mhttp.LOST_AFTER


def test_one_broken_file_doesnt_make_its_host_down(clock):
    with _client(lambda r: httpx.Response(503 if r.url.path == "/bad" else 200)) as client:
        for _ in range(60):
            assert client.get("https://a.test/bad").status_code == 503
            assert client.get("https://a.test/good").status_code == 200


def test_a_certificate_nobody_signed_isnt_asked_again(clock):
    asked = []

    def answer(request):
        asked.append(request)
        raise httpx.ConnectError("[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: self-signed certificate "
                                 "(_ssl.c:1000)", request=request)
    with _client(answer) as client:
        for _ in range(3):
            with pytest.raises(httpx.TransportError) as e:
                client.get("https://a.test/f")
            assert "its certificate isn't trusted (self-signed certificate)" in mhttp.network_error(e.value)
    assert len(asked) == 1


def test_a_new_run_asks_again_but_keeps_a_pause(clock):
    hosts = mhttp.COOLDOWNS
    hosts.failed("down.test", "connection refused", final=True)
    hosts.defer("busy.test", 3600)
    hosts.forgive()
    assert hosts.refusal("down.test") is None and "busy.test asks" in hosts.refusal("busy.test")


@pytest.mark.parametrize("error,said", [
    (httpx.ConnectError("[Errno -2] Name or service not known"), "DNS doesn't know its name"),
    (httpx.ConnectError("[Errno -3] Temporary failure in name resolution"), "DNS didn't answer"),
    (httpx.ConnectError("[Errno 111] Connection refused"), "connection refused"),
    (httpx.ConnectError("[SSL: WRONG_VERSION_NUMBER] wrong version number (_ssl.c:1000)"), "it doesn't speak https there"),
    (httpx.ReadTimeout("nothing came for 60 s"), "nothing came for 60 s"),
    (httpx.ReadTimeout(""), "it took too long to answer"),
    (httpx.ReadError("[Errno 104] Connection reset by peer"), "connection reset by peer")])
def test_connection_errors_in_words(error, said):
    assert mhttp.network_error(error) == said


def test_a_task_that_waits_for_a_host_lends_its_place():
    release = threading.Event()

    def waits():
        with mhttp.lending():
            assert release.wait(10)
        return "waited"
    with mhttp.NetworkExecutor(1) as ex:
        first = ex.submit(waits)
        assert ex.submit(lambda: "went on").result(5) == "went on"
        release.set()
        assert first.result(5) == "waited"


def test_no_more_places_than_asked_for_are_at_work():
    running, most, lock = [0], [0], threading.Lock()

    def work(_n):
        with mhttp.lending():
            time.sleep(0.01)
        with lock:
            running[0] += 1
            most[0] = max(most[0], running[0])
        time.sleep(0.01)
        with lock:
            running[0] -= 1
    with mhttp.NetworkExecutor(2) as ex:
        list(ex.map(work, range(20)))
    assert most[0] <= 2


# ── downloads ───────────────────────────────────────────────────────────────

def _pkg(url, body, **kw):
    name = url.rsplit("/", 1)[1]
    return PackageInfo(name=name, url=url, checksum=hashlib.sha256(body).hexdigest(), checksum_type="sha256",
                       size=len(body), repo_path=f"pool/{name}", filename=name, **kw)


def _download(tmp_path, packages, *, stop=None, conns=4, **kw):
    async def go():
        with Pool(tmp_path / "m") as pool, mhttp.NetworkExecutor(conns) as ex:
            return await downloader.download_mirror(packages, [], pool, "u", conns, executor=ex, stop_event=stop, **kw)
    return asyncio.run(go())


def _cuts_every(body, n):
    """Every connection brings `n` bytes and breaks; Range is understood."""
    def route(h):
        start = int((h.headers.get("Range") or "bytes=0-")[6:-1])
        extra = {"Content_Range": f"bytes {start}-{len(body) - 1}/{len(body)}"} if start else {}
        h.head(len(body) - start, 206 if start else 200, **extra)
        h.wfile.write(body[start:start + n])
        h.close_connection = True
    return route


def test_a_file_arrives_over_any_number_of_connections(tmp_path, up):
    body = os.urandom(3_000_000)
    up.routes["/big"] = _cuts_every(body, 200_000)
    summary = _download(tmp_path, [_pkg(up.url + "/big", body)])
    assert summary.ok and summary.downloaded == 1 and len(up.asked) >= 15


def test_what_never_gets_further_is_given_up(tmp_path, up):
    body = os.urandom(300_000)

    def route(h):                               # Range ignored: always the same first piece
        h.head(len(body))
        h.wfile.write(body[:100_000])
        h.close_connection = True
    up.routes["/big"] = route
    summary = _download(tmp_path, [_pkg(up.url + "/big", body)])
    assert summary.failed == 1 and len(up.asked) <= downloader._PKG_BREAKS + 2


def test_the_part_of_a_stopped_download_is_gone_on_with(tmp_path, up):
    body = os.urandom(3_000_000)
    up.routes["/big"] = stalls(body[:2_000_000])
    stop, came = threading.Event(), [0]

    def chunk(n):
        came[0] += n
        if came[0] >= 2_000_000:
            stop.set()
    began = time.monotonic()
    assert _download(tmp_path, [_pkg(up.url + "/big", body)], stop=stop, chunk_callback=chunk).stopped
    assert time.monotonic() - began < 10
    up.routes["/big"], up.asked[:] = _cuts_every(body, len(body)), []
    assert _download(tmp_path, [_pkg(up.url + "/big", body)]).ok
    assert up.asked == [("/big", "bytes=2000000-")]
    assert not list((tmp_path / "m/.pool/tmp").glob("*"))


def test_a_stop_between_two_attempts_keeps_the_part_too(tmp_path, up, monkeypatch):
    monkeypatch.setattr(downloader, "_PKG_BACKOFF", 30)
    monkeypatch.setattr(downloader, "_STOP_POLL", 0.05)
    body, stop = os.urandom(3_000_000), threading.Event()
    up.routes["/big"] = _cuts_every(body, 2_000_000)
    threading.Timer(1.0, stop.set).start()                  # it waits to go on by then
    pkg = _pkg(up.url + "/big", body)
    assert _download(tmp_path, [pkg], stop=stop).stopped
    assert [(p.name, p.stat().st_size) for p in (tmp_path / "m/.pool/tmp").iterdir()] == [
        (f"kept-sha256-{pkg.checksum}", 2_000_000)]


def test_a_kept_part_that_is_wrong_costs_only_itself(tmp_path, up):
    body = os.urandom(2_000_000)
    pkg = _pkg(up.url + "/big", body)
    with Pool(tmp_path / "m") as pool:
        downloader._kept_part(pool, pkg).write_bytes(b"z" * 1_500_000)
    up.routes["/big"] = _cuts_every(body, len(body))
    assert _download(tmp_path, [pkg]).ok


def test_kept_parts_outlive_the_day_other_leftovers_get(tmp_path):
    with Pool(tmp_path / "m") as pool:
        tmp = pool._tmp_dir
    for name, days in (("kept-sha256-a", 2), ("kept-sha256-b", 20), ("1-part-c", 2)):
        (tmp / name).write_bytes(b"x")
        os.utime(tmp / name, (time.time() - days * 86400,) * 2)
    with Pool(tmp_path / "m"):
        assert [p.name for p in tmp.iterdir()] == ["kept-sha256-a"]


def test_files_of_a_host_that_pauses_dont_hold_up_the_others(tmp_path, servers):
    slow, good = servers("127.0.0.2"), servers("127.0.0.3")
    later = time.monotonic() + 3
    slow_first = []

    def pauses(h):
        slow_first.append(h.path)
        h.reply(200, b"slow") if time.monotonic() > later else h.reply(503, Retry_After="3")
    packages, done = [], []
    for i in range(6):
        slow.routes[f"/s{i}"], good.routes[f"/g{i}"] = pauses, b"good"
        packages.append(_pkg(f"{slow.url}/s{i}", b"slow"))
    packages += [_pkg(f"{good.url}/g{i}", b"good") for i in range(6)]
    # (Largest first: the paused host's go first.)
    for p in packages[:6]:
        p.size = 10
    summary = _download(tmp_path, packages, conns=2,
                        progress=lambda name, result: done.append((name, time.monotonic())))
    assert summary.ok, summary.errors
    assert max(t for n, t in done if n[0] == "g") < later - 0.5 < min(t for n, t in done if n[0] == "s")


def test_a_dead_host_fails_all_its_files_at_once(tmp_path, monkeypatch):
    monkeypatch.setattr(mhttp, "BACKOFF", 0.05)
    monkeypatch.setattr(mhttp, "UNREACHABLE_AFTER", 0.5)
    url = f"http://127.0.0.1:{_free_port()}"
    results = []
    began = time.monotonic()
    summary = _download(tmp_path, [_pkg(f"{url}/f{i}", b"%d" % i) for i in range(3000)],
                        progress=lambda _n, r: results.append(r))
    assert time.monotonic() - began < 20
    assert summary.failed == 3000
    assert sum(r.unasked for r in results) > 2900 and "doesn't answer (connection refused)" in results[-1].error


def test_the_cli_says_that_in_one_line():
    from mmw.commands.mirror import Progress
    lines = []
    shown = Progress(lines.append)
    for i in range(500):
        shown.file(f"f{i}", downloader.DownloadResult(downloader.Status.FAILED, Path("x"), error="a.test doesn't answer",
                                                      unasked=True))
    shown.finish()
    assert lines == ["  [✗] f0: a.test doesn't answer", "  [✗] 499 more: a.test doesn't answer"]


def test_the_cli_says_how_a_large_file_goes(monkeypatch):
    from mmw.commands import mirror
    now, lines = [0.0], []
    monkeypatch.setattr(mirror.time, "monotonic", lambda: now[0])
    shown = mirror.Progress(lines.append)
    shown.planned(2, 1_000_000, True)
    for _ in range(61):
        now[0] += 1
        shown.chunk(5000)
        shown.tick()
    assert lines == ["  … 0 of 2 files, 300.0 KB of 1.0 MB, 5.0 KB/s, 2m 20s left"]


def test_speed_is_the_rate_of_a_link_that_delivers_in_bursts():
    speed, seen = Speed(), []
    for second in range(60):
        speed.add(65536 if second % 8 == 0 else 0, float(second))
        if second > 20:
            seen.append(speed.at(float(second)))
    assert 6000 < min(seen) and max(seen) < 14000
    assert speed.at(100.0) == 0


def test_the_card_tells_the_time_left_before_a_first_file_is_done():
    from mmw.tui.sync import MirrorCard
    card, shown = MirrorCard(config.MirrorConfig(name="m", provider="apt", source_url="https://x/y")), []
    card.query_one = lambda *_a: SimpleNamespace(update=shown.append)
    card.plan(4, 1_000_000, True)
    for t in range(1, 11):
        card.add_chunk_bytes(10_000)
        card._update_speed(float(t))
    card._refresh_stats(10.0)
    assert "ETA 1m" in shown[-1]


# ── answers that aren't the file ────────────────────────────────────────────

def _index(*names):
    return "".join(f"Package: {n}\nVersion: 1\nFilename: ./{n}.deb\nSize: 1\nSHA256: {hashlib.sha256(n.encode()).hexdigest()}\n\n"
                   for n in names).encode()


FLAT = config.MirrorConfig(name="flat", provider="apt-flat", source_url="http://up.test/flat", source="http://up.test/flat")


def _flat(answers, history=None):
    def answer(request):
        got = answers.get(request.url.path.rsplit("/", 1)[1], 404)
        if isinstance(got, httpx.Response):
            return got
        return httpx.Response(got) if isinstance(got, int) else httpx.Response(200, content=got)
    with _client(answer) as client:
        return get_provider("apt-flat").fetch_all(FLAT, client, history=history)


def _had(pool_dir, *paths):
    """What the unit's last sync left: these files."""
    pool = Pool(pool_dir)
    entries = []
    for path, body in paths:
        cs = hashlib.sha256(body).hexdigest()
        pool.add(body, cs, "sha256", path.rsplit("/", 1)[-1], len(body))
        entries.append((cs, path, KIND_META))
    pool.reconcile_refs("flat", entries, "http://up.test/flat")
    return pool


@pytest.mark.parametrize("answer,why", [(PAGE, "a web page came"), (b"", "names no packages now, and named 1"),
                                        (b"nonsense\n", "isn't a package index"), (503, "http 503")])
def test_a_flat_repository_isnt_emptied_by_a_wrong_answer(tmp_path, answer, why):
    with _had(tmp_path, ("Packages", _index("a")), ("a.deb", b"a")) as pool:
        with pytest.raises(ValueError, match=why):
            _flat({"Packages": answer}, UnitHistory(pool, "flat"))


def test_a_flat_index_cut_short_without_a_length_is_refused():
    whole = _index("a", "b")
    cut = httpx.Response(200, stream=httpx.ByteStream(whole[:-60]))
    with pytest.raises(ValueError, match="cut short"):
        _flat({"Packages": cut})


def test_a_flat_repository_on_a_host_with_a_page_for_everything_still_syncs():
    import gzip
    packages, files = _flat({"InRelease": PAGE, "Release": PAGE, "Release.gpg": PAGE, "Packages.xz": PAGE,
                             "Packages": PAGE, "Packages.gz": gzip.compress(_index("a"))})
    assert [p.name for p in packages] == ["a"] and [f.repo_path for f in files] == ["Packages.gz"]


def test_one_wrong_variant_of_an_index_the_mirror_has_is_said(tmp_path):
    import gzip
    good = gzip.compress(_index("a"))
    with _had(tmp_path, ("Packages", _index("a")), ("Packages.gz", good)) as pool:
        with pytest.raises(ValueError, match="Packages: a web page came"):
            _flat({"Packages": PAGE, "Packages.gz": good}, UnitHistory(pool, "flat"))


def _meta_sync(tmp_path, files, up):
    async def go():
        with Pool(tmp_path / "m") as pool, mhttp.NetworkExecutor(2) as ex:
            summary = await downloader.download_mirror([], files(), pool, "u", 2, executor=ex)
            return summary, {p: Path(pool.resolve("u", p)).read_bytes() for p in pool.ref_map("u")}
    return asyncio.run(go())


@pytest.mark.parametrize("release", [False, True])
@pytest.mark.parametrize("wrong", [PAGE, lambda h: h.reply(500)])
def test_a_file_nothing_vouches_for_keeps_its_last_good_copy(tmp_path, up, wrong, release):
    up.routes |= {"/tool.tar.gz": b"tool 1", "/tool.tar.gz.gpg": b"sig 1", "/list.json": b"[1]", "/other": b"o"}

    def files():
        return [MetadataFile(f"{up.url}/{n}", f"d/{n}", keeps_last=True, group="tool") for n in ("tool.tar.gz", "tool.tar.gz.gpg")] \
            + [MetadataFile(f"{up.url}/list.json", "list.json", keeps_last=True, reads_as="json", is_release=release),
               MetadataFile(f"{up.url}/other", "other")]
    summary, first = _meta_sync(tmp_path, files, up)
    assert summary.ok and not summary.metadata_errors
    up.routes |= {"/tool.tar.gz": b"tool 2", "/tool.tar.gz.gpg": wrong, "/list.json": wrong, "/other": b"p"}
    summary, second = _meta_sync(tmp_path, files, up)
    assert summary.metadata_ok and len(summary.metadata_errors) == 2
    assert all("the last good copy stays" in e for e in summary.metadata_errors)
    assert second == {**first, "other": b"p"}               # the new tarball waits for its signature


def test_the_upgraders_files_stay_when_their_listing_cant_be_read(tmp_path):
    from mmw.providers.apt import _fetch_dist_upgrader_files
    folder = "dists/noble/main/dist-upgrader-all/current/"
    said = []

    def ask(answer, history):
        with _client(lambda r: answer) as client:
            return [f.repo_path.rsplit("/", 1)[1] for f in _fetch_dist_upgrader_files(
                "http://up.test/dists/noble", "main", "noble", client, history, said.append)]
    with _had(tmp_path, (folder + "noble.tar.gz", b"t"), (folder + "noble.tar.gz.gpg", b"s")) as pool:
        for answer in (httpx.Response(200, content=PAGE), httpx.Response(503)):
            assert ask(answer, UnitHistory(pool, "flat")) == ["noble.tar.gz", "noble.tar.gz.gpg"]
            assert "couldn't be listed" in said.pop()
        assert ask(httpx.Response(404), UnitHistory(pool, "flat")) == [] and not said
        with pytest.raises(RuntimeError, match="couldn't list"):
            ask(httpx.Response(503), None)


def test_an_extra_file_isnt_replaced_by_a_login_page(tmp_path, up):
    up.routes |= {"/setup.list": b"deb x\n", "/guide": PAGE}
    unit = config.MirrorConfig(name="m", provider="apt", source_url=up.url, source=up.url,
                               extra_files=[f"{up.url}/setup.list", f"{up.url}/guide"])
    assert KeySyncCoordinator(tmp_path).sync_for(unit) == []
    up.routes["/setup.list"] = PAGE
    assert ["a web page came instead" in f for f in KeySyncCoordinator(tmp_path).sync_for(unit)] == [True]
    assert [p.read_bytes() for p in tmp_path.rglob("setup.list")] == [b"deb x\n"]


@pytest.mark.parametrize("wrong", [{"Release.gpg": PAGE}, {"InRelease": PAGE}, {"Release": b""}])
def test_a_login_page_isnt_a_release_file(wrong):
    from mmw.core.release_snapshots import fetch_release_files
    good = {"InRelease": b"Suite: x\n", "Release": b"Suite: x\n", "Release.gpg": b"sig"} | wrong
    with _client(lambda r: httpx.Response(200, content=good[r.url.path.rsplit("/", 1)[1]])) as client, \
            pytest.raises(RuntimeError, match="a web page came instead|an empty answer came"):
        fetch_release_files(client, "http://up.test/dists/noble")


def test_a_release_that_cant_be_read_is_asked_for_once_per_run():
    from mmw.core.release_snapshots import ReleaseSnapshots
    asked = []
    with _client(lambda r: (asked.append(r), httpx.Response(404))[1]) as client:
        releases = ReleaseSnapshots()
        for _component in range(3):
            with pytest.raises(RuntimeError, match="no usable Release"):
                releases.get(client, "http://up.test/dists/noble")
    assert len(asked) == 3                                   # InRelease, Release, Release.gpg


# ── finding a repository ────────────────────────────────────────────────────

def test_a_login_page_is_no_repository(servers):
    page = servers()
    page.routes = type("All", (dict,), {"get": lambda self, key, default=None: PAGE})()
    result = discover.detect_repository(page.url + "/debian")
    assert result.provider is None and not result.unanswered
    assert discover.expand_arch_placeholder(page.url + "/$(ARCH)", "$(ARCH)") == []


def test_a_listed_suite_makes_a_repository(up):
    up.routes |= {"/r/dists/": b'<a href="README/">x</a><a href="noble/">x</a>', "/r/dists/noble/Release": b"Suite: noble\nComponents: main\n"}
    result = discover.detect_repository(up.url + "/r")
    assert (result.provider, result.suite, result.components) == ("apt", "noble", ["main"])


def _add(tmp_path, up, capsys):
    from mmw.commands import add
    (tmp_path / "mmw.toml").write_text(f'[settings]\nmirror_dir = "{tmp_path}/m"\n')
    (tmp_path / "x.list").write_text(f"deb [trusted=yes] {up.url}/$(ARCH) /\n")
    code = add.run(file=tmp_path / "x.list", cfg_dir=tmp_path)
    return code, [s.url.rsplit("/", 1)[1] for s in config.load(tmp_path).sources], capsys.readouterr().err


def test_add_names_the_architecture_it_couldnt_ask_about(tmp_path, up, capsys):
    up.routes |= {"/amd64/Packages": _index("a"), "/arm64/InRelease": lambda h: h.reply(503)}
    code, added, err = _add(tmp_path, up, capsys)
    assert code == 1 and added == ["amd64"] and "arm64 couldn't be asked about (http 503)" in err
    up.routes["/arm64/InRelease"] = None
    up.routes["/arm64/Packages"] = _index("a")
    assert _add(tmp_path, up, capsys) == (0, ["amd64", "arm64"], "")


def test_the_tui_names_it_too(tmp_path, up):
    async def go():
        from textual.app import App
        from mmw.tui.custom_repo import StepCustom
        from waiting import until
        up.routes |= {"/amd64/Packages": _index("a"), "/arm64/InRelease": lambda h: h.reply(503)}
        notes = []

        class Host(App):
            def compose(self):
                yield StepCustom()

            def notify(self, message, **kw):
                notes.append(message)
        app = Host()
        async with app.run_test() as pilot:
            pane = app.query_one(StepCustom)
            pane._probe_gen += 1
            pane._resolve_url_placeholder_worker(up.url + "/$(ARCH)", "$(ARCH)", pane._probe_gen)
            await until(pilot, lambda: notes, 20)
        assert "arm64 couldn't be asked about (http 503)" in notes[0]
    asyncio.run(go())


def test_a_suite_that_cant_be_asked_about_isnt_an_empty_one(up):
    page = b'<a href="noble/">x</a><a href="jammy/">x</a>'
    release = b"Suite: noble\nComponents: main\nArchitectures: amd64\nSHA256:\n " + b"0" * 64 + b" 1 main/binary-amd64/Packages\n"
    up.routes |= {"/dists/": page, "/dists/noble/": b'<a href="main/">x</a>', "/dists/noble/InRelease": release,
                  "/dists/noble/main/": b'<a href="binary-amd64/">x</a>'}
    for path in ("", "InRelease", "Release"):
        up.routes[f"/dists/jammy/{path}"] = lambda h: h.reply(503)
    units, notes, errors = resolve_sources([config.SourceConfig(url=up.url)])
    assert [u.suite for u in units] == ["noble"]
    assert len(errors) == 1 and "jammy" in errors[0] and "http 503" in errors[0] and not any("skipped" in n for n in notes)


# ── VS Code: an extension the Marketplace doesn't name, once ────────────────

def test_an_extension_the_marketplace_leaves_out_once_stays(tmp_path, monkeypatch):
    from vscode_fakes import FakeUpstream
    from mmw.providers.vscode import marketplace as mp
    from mmw.providers.vscode import provider as vsc
    fake, hidden = FakeUpstream(), set()
    monkeypatch.setattr(vsc, "_client", fake.client)
    monkeypatch.setattr(downloader, "_thread_client", fake.client)
    real = mp.by_names
    monkeypatch.setattr(mp, "by_names", lambda *a, **k: {i: e for i, e in real(*a, **k).items() if i not in hidden})
    src = config.VscodeSource(provider="vscode", kinds=["extensions"], platforms=["linux-x64"],
                              extensions={"ids": ["ms-python.python", "ms-python.vscode-pylance"], "prerelease": True})

    def day():
        from mmw.providers.base import ResolveContext
        units, notes, errors = resolve_sources([src], context=ResolveContext(mirror_dir=tmp_path))
        assert not errors

        async def go():
            with Pool(tmp_path) as pool, mhttp.NetworkExecutor(2) as ex:
                for u in units:
                    assert (await sync_mirror(u, pool=pool, mirror_dir=tmp_path, max_connections=2, executor=ex)).ok
                return {p.rsplit("/", 1)[1] for u in units for p in pool.ref_map(u.name) if p.startswith(".vscode-meta/extensions/")}
        return asyncio.run(go()), "\n".join(notes)
    first, _ = day()
    assert "ms-python.vscode-pylance.json" in first
    hidden.add("ms-python.vscode-pylance")
    kept, said = day()
    assert kept == first and "⚠" in said and "kept as they were" in said
    hidden.clear()
    assert day()[0] == first                                 # a blip: nothing is remembered of it
    hidden.add("ms-python.vscode-pylance")
    assert day()[0] == first
    gone, said = day()                                       # the second time running it is believed
    assert "ms-python.vscode-pylance.json" not in gone and "ms-python.python.json" in gone


# ── an archive that republishes during a sync ───────────────────────────────

def test_files_of_a_suite_that_came_half_are_no_point_of_their_own(tmp_path, monkeypatch):
    monkeypatch.setattr(downloader, "_BY_HASH_BACKOFF", 0)
    from apt_upstream import UpstreamRepo
    from debs import make_deb
    from mmw.core.points import record_points_after_sync
    old, mid, new = (make_deb(tmp_path / "debs", "tool", v) for v in ("1.0", "2.0", "3.0"))
    repo = UpstreamRepo(tmp_path, {("noble", "main"): [old]})
    try:
        src = repo.source(["noble"])
        cfg = config.Config(settings=config.Settings(mirror_dir=tmp_path / "m"), sources=[src],
                            networks=[config.NetworkConfig(name="lab", root=tmp_path / "pub", nginx=False)])

        def day():
            units, _n, errors = resolve_sources([src])
            assert not errors

            async def go():
                with Pool(tmp_path / "m") as pool, mhttp.NetworkExecutor(2) as ex:
                    return [await sync_mirror(u, pool=pool, mirror_dir=tmp_path / "m", max_connections=2, executor=ex)
                            for u in units]
            summaries = asyncio.run(go())
            failed = []
            record_points_after_sync(cfg, tmp_path / "m", {src.identity}, say=lambda _l: None, outcomes=summaries,
                                     attempted=units, failed=failed)
            with Pool(tmp_path / "m", read_only=True) as pool:
                return failed, sorted(pool.track_of_point(p.id).name for p in pool.repository_points())
        assert day() == ([], [f"{units_base(src)}/dists/noble"])
        repo.republish({("noble", "main"): [mid]}, "Fri, 22 Apr 2022 17:16:08 UTC")
        real = downloader._download_sync

        def during(*a, **k):
            out = real(*a, **k)
            repo.republish({("noble", "main"): [new]}, "Sat, 23 Apr 2022 17:16:08 UTC")
            return out
        monkeypatch.setattr(downloader, "_download_sync", during)
        failed, tracks = day()
        assert failed and tracks == [f"{units_base(src)}/dists/noble"]
    finally:
        repo.close()


def units_base(src):
    return src.to_mirrors()[0].mirror_base


# ── Ctrl-C and x ────────────────────────────────────────────────────────────

@pytest.fixture
def stuck(tmp_path):
    """A config whose one deb begins to arrive and then hangs."""
    from apt_upstream import UpstreamRepo
    from debs import make_deb
    repo = UpstreamRepo(tmp_path, {("noble", "main"): [make_deb(tmp_path / "debs", "tool", "1.0")]})
    asked = threading.Event()
    handler = repo.server.RequestHandlerClass.func
    real = handler.do_GET

    def do_get(self):
        if not self.path.endswith(".deb"):
            return real(self)
        self.send_response(200)
        self.send_header("Content-Length", "528")
        self.end_headers()
        self.wfile.write(b"x")
        asked.set()
        time.sleep(60)
    handler.do_GET = do_get
    cfg = config.Config(settings=config.Settings(mirror_dir=tmp_path / "m"), sources=[repo.source(["noble"])])
    config.save(cfg, tmp_path)
    yield SimpleNamespace(cfg=cfg, dir=tmp_path, asked=asked)
    handler.do_GET = real
    repo.close()


def test_ctrl_c_ends_a_sync_that_waits_for_a_file(stuck):
    env = os.environ | {"MMW_NO_UPDATE_CHECK": "1"}
    p = subprocess.Popen([sys.executable, "-c", "import signal; signal.signal(signal.SIGINT, signal.default_int_handler); "
                          "from mmw.cli import app; app()", "sync", "--quiet"],
                         cwd=stuck.dir, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        assert stuck.asked.wait(30)
        p.send_signal(signal.SIGINT)
        began = time.monotonic()
        out, _ = p.communicate(timeout=20)
        assert time.monotonic() - began < 8
    finally:
        p.kill()
    assert p.returncode == 130 and "Stopping" in out and "Interrupted." in out and "Traceback" not in out


def test_a_second_ctrl_c_ends_mmw_at_once():
    code = ("import time\nfrom mmw.commands.common import stop_on_interrupt\nwith stop_on_interrupt() as stop:\n"
            "    print('ready', flush=True)\n    while True:\n        time.sleep(.05)\n        if stop.is_set(): print('stopping', flush=True)")
    p = subprocess.Popen([sys.executable, "-c", "import signal; signal.signal(signal.SIGINT, signal.default_int_handler)\n" + code],
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        assert p.stdout.readline() == "ready\n"
        p.send_signal(signal.SIGINT)
        assert p.stdout.readline() == "stopping\n"
        p.send_signal(signal.SIGINT)
        assert p.wait(10) == 130
    finally:
        p.kill()


def test_x_in_the_tui_stops_and_only_then_says_so(stuck):
    async def go():
        from mmw.tui.app import MmwApp
        from waiting import until
        app = MmwApp(stuck.cfg, stuck.dir, initial_section="sync", start_sync_selection=(([], []), False))
        async with app.run_test(size=(140, 40)) as pilot:
            await until(pilot, stuck.asked.is_set, 30)
            view, said = app.active_sync, []
            section = app.screen
            real = section.set_status
            section.set_status = lambda text, *a, **k: (said.append((text, view.draining)), real(text, *a, **k))
            began = time.monotonic()
            section._ask_stop()
            await until(pilot, lambda: app.screen.query("#confirm"), 10)
            await pilot.click("#confirm")
            await until(pilot, lambda: any("Sync stopped" in t for t, _d in said), 15)
            assert time.monotonic() - began < 10
        assert not any(draining for text, draining in said if "Sync stopped" in text)
    asyncio.run(go())


def test_a_stop_ends_uv(tmp_path):
    """The provider hands the resolve's stop to uv's own loop."""
    from mmw.providers.base import ResolveContext
    from mmw.providers.pypi import uv
    stop = threading.Event()
    seen = []
    real = uv.compile_for
    uv.compile_for = lambda *a, cancelled=None, **k: (stop.set(), seen.append(cancelled()), uv.Compiled([], uv.CANCELLED, False))[2]
    try:
        src = config.PypiSource(provider="pypi", pythons=["3.12"], platforms=["linux-glibc"], arches=["amd64"], requirements=["a"])
        resolve_sources([src], context=ResolveContext(mirror_dir=tmp_path, stop_event=stop))
    finally:
        uv.compile_for = real
    assert seen == [True]
