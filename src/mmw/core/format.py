"""Human-readable formatting helpers shared by all frontends."""

STALLED = object()  # sentinel for fmt_eta: no activity for too long


def fmt_size(n: float) -> str:
    """Decimal units (1 TB = 10¹² bytes), as drive labels and `df -H` use —
    dividing by 1024 under a "TB" label read ~9% low beside them."""
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1000:
            return f"{n:.1f} {unit}"
        n /= 1000
    return f"{n:.1f} PB"


def fmt_speed(bps: float) -> str:
    return fmt_size(int(bps)) + "/s"


def fmt_duration(secs: float) -> str:
    if secs <= 0:
        return "…"
    s = int(secs)
    if s < 60:
        return f"{s}s"
    if s < 3600:
        return f"{s // 60}m {s % 60:02d}s"
    return f"{s // 3600}h {(s % 3600) // 60}m"


def fmt_eta(secs) -> str:
    if secs is STALLED:
        return "--:--"
    if secs <= 0:
        return "..."
    return fmt_duration(secs)


def fmt_timings(timings: dict[str, float]) -> str:
    """`phase 1.23s · other 0.40s` — every result's timing line."""
    return " · ".join(f"{phase} {seconds:.2f}s" for phase, seconds in timings.items())


def failure_reason(error: str) -> str:
    """A failed download's error, short enough to group and show on one
    line: the first line, without the URL httpx puts in it (the file name
    is shown beside it already). `Server error '503 Service Unavailable'
    for url '…'` → `503 Service Unavailable`."""
    line = (error or "unknown error").strip().splitlines()[0]
    line = line.split(" for url ", 1)[0]
    for prefix in ("Client error ", "Server error ", "Redirect response "):
        if line.startswith(prefix):
            line = line[len(prefix):].strip("'")
    return line if len(line) <= 80 else line[:79] + "…"
