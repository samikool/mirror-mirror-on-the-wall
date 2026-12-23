"""Whether a requirements list resolves for each of its targets: `mmw source
check`, `mmw add pypi --check` and the TUI's Check requirements."""
from mmw.providers.pypi import uv as uvmod
from mmw.providers.pypi.targets import targets


def uv_reason(error: str) -> str:
    """The sentence worth showing from a uv failure: its "╰─▶ Because …"
    explanation joined onto one line, else its first line."""
    lines = error.splitlines()
    start = next((i for i, line in enumerate(lines) if "╰─▶" in line), None)
    if start is None:
        return next((line.strip(" ×") for line in lines if line.strip()), "uv failed")
    reason = [lines[start].split("╰─▶", 1)[1]]
    for line in lines[start + 1:]:
        if not line.strip() or line.strip().startswith(("hint:", "help:", "×")):
            break
        reason.append(line)
    return " ".join(" ".join(reason).split())


def check_requirements(source, *, config_dir, cache_dir, progress=None, cancelled=None) -> list[str]:
    """Resolve `source`'s requirements list for each of its targets with uv —
    nothing saved, nothing synced. One line per target, or one message."""
    try:
        lines = source.requirement_lines(config_dir)
    except (OSError, ValueError) as e:
        return [f"Requirements not read — {e}"]
    if not lines:
        return ["No requirements to check."]
    ts = targets(source.pythons, source.platforms, source.arches)
    out = []
    for i, target in enumerate(ts, start=1):
        if cancelled is not None and cancelled():
            return out                     # superseded: stop spending uv runs on it
        if progress:
            progress(f"Checking {target.key} ({i}/{len(ts)})…")
        got = uvmod.compile_for(lines, target, source.floors, cache_dir=cache_dir, cancelled=cancelled)
        if got.error == "cancelled":
            return out
        if got.error is None:
            out.append(f"{target.key}: ✓ {len(got.pins)} packages"
                       + (" — needs source builds" if got.built else ""))
        else:
            out.append(f"{target.key}: ✗ {uv_reason(got.error)}")
    return out
