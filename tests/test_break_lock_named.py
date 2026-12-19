"""Every refusal that names `--break-lock` names a command that takes it."""
import re
from pathlib import Path

from typer.testing import CliRunner

from mmw.cli import app
from mmw.site.lock import LockHeld

SRC = Path(__file__).resolve().parents[1] / "src" / "mmw"
ANSI = re.compile(r"\x1b\[[0-9;]*m")


def _help(command):
    return ANSI.sub("", CliRunner().invoke(app, ["site", command, "--help"]).output)


NAMED = re.compile(r"mmw site ([a-z-]+)(?: [^\"'\n`]*?)? --break-lock")


def test_the_lock_refusal_names_a_command_that_exists_and_takes_it():
    said = str(LockHeld("host 1 2026-12-12T10:00:00"))
    assert "--break-lock" in said and NAMED.search(said), said
    command = NAMED.search(said).group(1)
    out = _help(command)
    assert "--break-lock" in out, out


def test_every_message_in_the_source_naming_break_lock_names_a_command_that_takes_it():
    named = set()
    for path in SRC.rglob("*.py"):
        text = path.read_text()
        if path.name == "cli.py":                          # where the option is declared
            continue
        for line in text.splitlines():
            if "--break-lock" not in line or line.lstrip().startswith("#"):
                continue
            if '["--break-lock"]' in line:                 # an argv built, not a message
                continue
            found = NAMED.search(line)
            assert found, f"{path.name}: names --break-lock with no command that takes it: {line.strip()}"
            named.add(found.group(1))
    assert named
    for command in named:
        out = _help(command)
        assert "--break-lock" in out, f"mmw site {command} has no --break-lock"
