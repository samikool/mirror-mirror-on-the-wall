"""Many files between this machine and a root, over one connection.

A move and a bundle carry every file of a repository. Over ssh a connection
and a new mmw per file cost more than half a second each, whatever the
file's size; here one `mmw site _root export-many` (or `import-many`)
carries them all. The reader asks for a batch of checksums and reads the
files in that order; the writer frames each as an apply does. The remote
reads a whole batch before it answers, so the two never wait on each other.

A root on this machine answers the same calls from its own store."""
import json
import os
import threading
from contextlib import contextmanager

from mmw.site import remote, ssh

BATCH = 1000            # checksums asked for at once: one round trip each


def batches(items, size: int = BATCH):
    """`items` in lists of at most `size`."""
    out: list = []
    for x in items:
        out.append(x)
        if len(out) >= size:
            yield out
            out = []
    if out:
        yield out


class LocalReader:
    """Files out of a root's own store."""

    def __init__(self, root):
        self._root = root

    def __enter__(self) -> "LocalReader":
        return self

    def __exit__(self, *exc) -> None:
        pass

    def ask(self, checksums: list[str]) -> None:
        """What is opened next, in this order (nothing to prepare here)."""

    @contextmanager
    def open(self, checksum: str):
        """(the file, its size — None when it can't be told)."""
        with self._root.export_blob(checksum) as fh:
            try:
                size = os.fstat(fh.fileno()).st_size
            except (AttributeError, OSError, ValueError):
                size = None
            yield fh, size


class LocalWriter:
    """Files into a root's own store."""

    def __init__(self, root):
        self._root = root

    def __enter__(self) -> "LocalWriter":
        return self

    def __exit__(self, *exc) -> None:
        pass

    def add(self, fh, checksum: str, size: int) -> None:
        self._root.import_blob(fh, checksum)


class Beats:
    """While a remote waits on this side it hears a line now and then: a run
    whose network died without a word ends itself, one that waits for a slow
    disk here does not (`remote.patient`). `write()` sends one beat; `lock`
    keeps it out of the middle of a file."""

    def __init__(self, write, every: float = remote.BEAT):
        self.lock = threading.Lock()
        self._write, self._every, self._over = write, every, threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> "Beats":
        self._thread.start()
        return self

    def _run(self) -> None:
        while not self._over.wait(self._every):
            with self.lock:
                if self._over.is_set():
                    return
                try:
                    self._write()
                except (OSError, ValueError):       # gone, or closed: the next real write says so
                    return

    def stop(self) -> None:
        self._over.set()


class _Remote:
    """One `_root VERB` on the root's host, its answers read after whatever
    the login shell there prints."""

    VERB, BEAT = "", b""

    def __init__(self, root):
        self._root, self._proc, self._greeted = root, None, False

    def __enter__(self):
        return self

    def _start(self):
        if self._proc is None:                      # not before the first file: there may be none
            self._proc = ssh.popen(self._root.host, ssh.mmw_argv("site", "_root", self.VERB, self._root.path))
            self._beats = Beats(self._beat).start()
        return self._proc

    def _beat(self) -> None:
        self._proc.stdin.write(self.BEAT)
        self._proc.stdin.flush()

    def _answer(self) -> dict | None:
        """The next line the remote says; None: it ended."""
        if not self._greeted:
            self._greeted = True
            if not ssh.skip_greeting(self._proc.stdout):
                return None
        line = self._proc.stdout.readline()
        if not line:
            return None
        try:
            got = json.loads(line)
        except ValueError:
            got = None
        if not isinstance(got, dict):
            raise ValueError(f"couldn't read the answer from {self._root.host} — try again")
        if got.get("event") == "error":
            raise self._error(got)
        return got

    def _error(self, event: dict) -> Exception:
        from mmw.site.sshroot import older, remote_error
        if str(event.get("message", "")).startswith("unknown verb"):
            return older(self._root, "send many files at once")
        return remote_error(event, event.get("code", 1))

    def _ended(self) -> Exception:
        """The remote is gone without a word of its own: why."""
        self._beats.stop()
        self._close_stdin()
        self._proc.stdout.close()
        if self._proc.wait() == 255:
            return ssh.SshError(ssh.UNREACHABLE.format(host=self._root.host))
        return ValueError(f"{self._root.host} stopped part-way through the files — check its disk "
                          "(mmw site verify), then try again")

    def _close_stdin(self) -> None:
        try:
            self._proc.stdin.close()
        except OSError:
            pass

    def _abandon(self) -> None:
        """Left early (a stop, a failure): ended, never waited on."""
        from mmw.site.sshroot import _end
        self._beats.stop()
        self._proc.stdout.close()
        _end(self._proc)
        self._close_stdin()


class RemoteReader(_Remote):
    VERB, BEAT = "export-many", b"[]\n"

    def ask(self, checksums: list[str]) -> None:
        proc = self._start()
        try:
            with self._beats.lock:
                proc.stdin.write(json.dumps(checksums).encode() + b"\n")
                proc.stdin.flush()
        except OSError:
            self._answer()                          # why, when it said so
            raise self._ended() from None

    @contextmanager
    def open(self, checksum: str):
        head = self._answer()
        if head is None:
            raise self._ended()
        if head.get("c") != checksum:
            raise ValueError(f"{self._root.host} sent another file than the one asked for — try again")
        body = _Body(self._proc.stdout, head["size"], self._ended)
        yield body, head["size"]
        body.drain()

    def __exit__(self, kind, *exc) -> None:
        if self._proc is None:
            return
        if kind is not None:
            return self._abandon()
        self._beats.stop()
        self._close_stdin()                         # nothing more is asked: it ends
        self._proc.stdout.close()
        self._proc.wait()


class _Body(remote._Bounded):
    """One file's bytes off the connection; cut short, the reason."""

    def __init__(self, fh, size: int, ended):
        super().__init__(fh, size)
        self._ended = ended

    def read(self, n: int = -1) -> bytes:
        try:
            return super().read(n)
        except EOFError:
            raise self._ended() from None


class RemoteWriter(_Remote):
    VERB, BEAT = "import-many", remote.BEAT_LINE

    def add(self, fh, checksum: str, size: int) -> None:
        proc = self._start()
        try:
            with self._beats.lock:
                remote.write_member(proc.stdin, checksum, "blob", fh, size, linkname=checksum)
        except EOFError:
            raise ValueError(f"{checksum[:12]}… is shorter than it should be in the root it comes from — "
                             "mmw site verify --repair there") from None
        except BrokenPipeError:
            raise self._why() from None

    def _why(self) -> Exception:
        try:
            self._answer()
        except Exception as e:  # noqa: BLE001 — what the remote said is the answer
            return e
        return self._ended()

    def __exit__(self, kind, *exc) -> None:
        """Every file is in the store there once this returns."""
        if self._proc is None:
            return
        if kind is not None:
            return self._abandon()
        self._beats.stop()
        try:
            with self._beats.lock:
                remote.write_end(self._proc.stdin)
                self._proc.stdin.close()
            done = self._answer()
        except BrokenPipeError:
            raise self._why() from None
        if done is None:
            raise self._ended()
        self._proc.stdout.close()
        self._proc.wait()
