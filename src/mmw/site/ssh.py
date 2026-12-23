"""Roots over ssh: the one way mmw talks to another machine.

Only the system `ssh`, always non-interactive (`BatchMode=yes`) and never
accepting a host key on anyone's behalf (`StrictHostKeyChecking=yes`).
mmw never stores, copies, reads, logs or shows a key, a passphrase or a
password: keys live in the user's agent and ssh config. A host that won't
let mmw in without a prompt is a hard failure, said in fixed words — ssh's
own stderr is never echoed."""
import re
import shlex
import subprocess
from pathlib import Path

KEY_AUTH = "{host} needs key-based ssh access for mmw (a security requirement) — configure it and try again"
HOST_KEY = ("{host}'s host key isn't known (or changed) — connect once with plain ssh to check it; "
            "mmw never accepts one for you")
UNREACHABLE = "can't reach {host}"
DROPPED = ("the connection to {host} dropped before it answered — what was asked may be done there all the same: "
           "check mmw site status")
OPTIONS = ("-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=15",
           # A connection that dies silently is noticed within a minute, never a hang.
           "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=4")


class SshError(Exception):
    """An ssh root mmw can't use; the message is always one of the fixed ones."""


class Dropped(SshError):
    """The connection went after the command there had begun."""


# Said before every command's own output: a login shell there may print a
# greeting first (an `echo` in .bashrc), and what comes before this is not ours.
MARK = b"--mmw-begins--"
_MARKED = f'echo {MARK.decode()}; exec "$@"'


def answers(lines):
    """A remote's output, line by line, without what its login shell printed."""
    ours = False
    for line in lines:
        if ours:
            yield line
        elif line.rstrip(b"\r\n").endswith(MARK):
            ours = True


def skip_greeting(fh) -> bool:
    """`fh` read up to the command's own output; False: it never began."""
    while line := fh.readline():
        if line.rstrip(b"\r\n").endswith(MARK):
            return True
    return False


def parse_location(loc: str) -> tuple[str, str | None, str]:
    """("ssh", host, path) for `[user@]host:/path`, else ("local", None, loc)."""
    m = re.match(r"^([^/\\:]+):(.+)$", loc)
    if m and not re.match(r"^[A-Za-z]$", m.group(1)) and not loc.startswith((".", "/", "-")):
        return "ssh", m.group(1), m.group(2)
    return "local", None, loc


def ssh_argv(host: str, remote: list[str], *, quiet: bool = False) -> list[str]:
    """`quiet`: ssh keeps its own messages to itself (its exit code still says)."""
    if host.startswith("-"):
        raise SshError(f"{host!r} isn't a host")      # never an ssh option in disguise
    return ["ssh", *OPTIONS, *(["-o", "LogLevel=QUIET"] if quiet else []), "--", host,
            " ".join(shlex.quote(a) for a in ["sh", "-c", _MARKED, "sh", *remote])]


def _failure(host: str, returncode: int, stderr: bytes) -> SshError:
    text = stderr.decode("utf-8", "replace")
    if "Host key verification failed" in text or "REMOTE HOST IDENTIFICATION HAS CHANGED" in text:
        return SshError(HOST_KEY.format(host=host))
    if "Permission denied" in text or "publickey" in text:
        return SshError(KEY_AUTH.format(host=host))
    return SshError(UNREACHABLE.format(host=host))


def check_access(host: str) -> None:
    """Can mmw get in without a prompt? A fixed-message `SshError` if not."""
    r = subprocess.run(ssh_argv(host, ["true"]), capture_output=True, stdin=subprocess.DEVNULL)
    if r.returncode != 0:
        raise _failure(host, r.returncode, r.stderr)


class RemoteFailed(Exception):
    """The remote command ran and failed (exit code, its stdout) — not ssh."""

    def __init__(self, code: int, stdout: bytes):
        super().__init__(f"remote command failed ({code})")
        self.code, self.stdout = code, stdout


def run(host: str, remote: list[str], *, input: bytes | None = None, timeout: float | None = None) -> bytes:
    """Run `remote` on `host`; its stdout. ssh failing (255) is an `SshError`
    in fixed words; the remote command failing is `RemoteFailed`."""
    r = subprocess.run(ssh_argv(host, remote), input=input, capture_output=True, timeout=timeout,
                       stdin=None if input is not None else subprocess.DEVNULL)
    _greeting, begun, out = r.stdout.partition(MARK + b"\n")
    if r.returncode == 255:
        raise Dropped(DROPPED.format(host=host)) if begun else _failure(host, r.returncode, r.stderr)
    if r.returncode != 0:
        raise RemoteFailed(r.returncode, out)
    return out


def stream(host: str, remote: list[str], *, out, err, input: bytes | None = None) -> int:
    """Run `remote` on `host`, each line of its stdout to `out(line)` and of
    its stderr to `err(line)` as they come (from two threads); its exit code.
    ssh failing (255) is an `SshError` in fixed words. Check the host first
    (`check_remote_mmw`): it says what is wrong, ssh itself is kept quiet."""
    import threading
    proc = subprocess.Popen(ssh_argv(host, remote, quiet=True), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            stdin=subprocess.PIPE if input is not None else subprocess.DEVNULL)

    def pump_err() -> None:
        for raw in proc.stderr:
            err(raw.decode("utf-8", "replace").rstrip("\n"))
    t = threading.Thread(target=pump_err, daemon=True)
    t.start()
    if input is not None:                  # small (a key file): written whole before reading
        try:
            proc.stdin.write(input)
            proc.stdin.close()
        except BrokenPipeError:
            pass
    begun = False
    for raw in answers(proc.stdout):
        begun = True
        out(raw.decode("utf-8", "replace").rstrip("\n"))
    proc.wait()
    t.join()
    if proc.returncode == 255:
        raise Dropped(DROPPED.format(host=host)) if begun else SshError(UNREACHABLE.format(host=host))
    return proc.returncode


def popen(host: str, remote: list[str]) -> subprocess.Popen:
    """`remote` on `host` with stdin and stdout as pipes (a stream); stderr is
    kept from the terminal and never shown. Its output begins after
    `skip_greeting` (or through `answers`)."""
    return subprocess.Popen(ssh_argv(host, remote), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL)   # never read, so never a pipe that fills


# ── the mmw on the other end ─────────────────────────────────────────────────

# A non-interactive ssh session rarely has ~/.local/bin on its PATH: the
# installer's default home for mmw is put first.
REMOTE_MMW = 'PATH="$HOME/.local/bin:$PATH"; exec mmw "$@"'
# What was unpacked goes however it ends: a cut connection, a failed install.
INSTALL = ('d=$(mktemp -d) || exit 1; trap \'rm -rf "$d"\' EXIT; trap "exit 1" HUP INT TERM PIPE; '
           'tar -xf - -C "$d" && sh "$d"/mmw-*/install.sh')


class RemoteMmw(ValueError):
    """The remote host has no mmw, or one too old to talk to. `reason` is
    the problem without the how-to (the TUI offers the install instead);
    `installable` when installing this mmw there would fix it."""

    def __init__(self, message: str, *, reason: str | None = None, installable: bool = False):
        super().__init__(message)
        self.reason = reason or message
        self.installable = installable


def mmw_argv(*args: str) -> list[str]:
    return ["sh", "-c", REMOTE_MMW, "mmw", *args]


_checked: set[str] = set()


def forget_checked() -> None:
    _checked.clear()


def check_remote_mmw(host: str) -> None:
    """The remote's mmw is there and no older than this one (checked once per
    host); a `RemoteMmw` that says how to install it otherwise."""
    if host in _checked:
        return
    from packaging.version import InvalidVersion, Version

    from mmw.core.runtime import mmw_version
    here = mmw_version()
    hint = (f"— carry mmw-{here}-<arch>.tar across and: mmw site open {host}:/PATH --install "
            f"mmw-{here}-<arch>.tar (it is pushed over this same key-based ssh)")
    try:
        out = run(host, mmw_argv("--version")).decode().strip()
    except RemoteFailed:
        reason = f"mmw isn't installed on {host}"
        raise RemoteMmw(f"{reason} {hint}", reason=reason, installable=True) from None
    there = out.split()[-1] if out else ""
    try:
        older = Version(there) < Version(here)
    except InvalidVersion:
        reason = f"mmw on {host} says {out!r}, not a version"
        raise RemoteMmw(f"{reason} {hint}", reason=reason, installable=True) from None
    if older:
        reason = f"mmw on {host} is older ({there} < {here})"
        raise RemoteMmw(f"{reason} {hint}", reason=reason, installable=True)
    _checked.add(host)


def remote_arch(host: str) -> str:
    """The remote machine's architecture, as installers name it (`uname -m`)."""
    m = run(host, ["uname", "-m"]).decode().strip()
    return {"arm64": "aarch64"}.get(m, m)


def install_remote(host: str, installer, progress=None) -> None:
    """Stream an installer tar (`mmw-<version>-<arch>.tar`) to `host` and run
    its install.sh there — over the same key-based ssh, nothing copied first.
    `progress(bytes)` as each piece goes."""
    from mmw.core import disk_io
    proc = popen(host, ["sh", "-c", INSTALL])
    try:
        with disk_io.ops.open_rb(installer) as fh:
            while chunk := fh.read(1 << 20):
                proc.stdin.write(chunk)
                if progress:
                    progress(len(chunk))
        proc.stdin.close()
    except BrokenPipeError:
        pass
    proc.stdout.read()
    proc.wait()
    if proc.returncode == 255:
        raise SshError(UNREACHABLE.format(host=host))
    if proc.returncode != 0:
        raise RemoteMmw(f"installing mmw on {host} failed (exit {proc.returncode}) — "
                        f"run the installer there by hand: tar -xf {Path(str(installer)).name} && sh mmw-*/install.sh")
    _checked.discard(host)
