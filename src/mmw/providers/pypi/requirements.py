"""The requirements list: what must install *together*, per target.

uv resolves the list (backtracking, against the index) to exact pins. A pin
the target can install from a wheel at its floor contributes that release's
wheels; one it can only build from source contributes its sdist and pulls in
the sdist's build requirements, resolved for the same target and followed
the same way until nothing new appears. Files are collected by the same rule
as the straight mirror (`collect_release`).
"""
from collections.abc import Callable
from dataclasses import dataclass, field

from packaging.version import InvalidVersion, Version

from mmw.providers.pypi.closure import KeepSet, Report, collect_release
from mmw.providers.pypi.targets import Floors, TagMatcher, Target, requires_python_ok


@dataclass
class ReqResult:
    keep: KeepSet
    report: Report
    failed: set[str] = field(default_factory=set)            # target keys
    built: list[tuple[str, str]] = field(default_factory=list)   # (target key, "name==version")


def _release_files(universe, name: str, version: str) -> list:
    try:
        want = Version(version)
    except InvalidVersion:
        return []
    out = []
    for f in universe.files(name):
        try:
            if Version(f.version) == want:
                out.append(f)
        except InvalidVersion:
            continue
    return out


def _how(files, target: Target, matcher: TagMatcher):
    """("wheel" | "yanked", None) when a wheel installs at the floor, ("sdist" |
    "yanked-sdist", the sdist) when only the source does, (None, None) when
    neither. A yanked file only when nothing else installs: an exact pin."""
    for allow_yanked, how in ((False, "wheel"), (True, "yanked")):
        if any(f.kind == "wheel" and (allow_yanked or not f.yanked)
               and requires_python_ok(f.requires_python, target)
               and matcher.priority(f.wheel_tags) is not None for f in files):
            return how, None
    for allow_yanked, how in ((False, "sdist"), (True, "yanked-sdist")):
        sdist = next((f for f in files if f.kind == "sdist" and (allow_yanked or not f.yanked)
                      and requires_python_ok(f.requires_python, target)), None)
        if sdist is not None:
            return how, sdist
    return None, None


def resolve_requirements(lines: list[str], targets: list[Target], floors: Floors, *, sdists: bool,
                         universe, compile_fn: Callable, build_fn: Callable, stop_event=None,
                         progress=None) -> ReqResult:
    """`compile_fn(lines, target, exclude)`: `exclude` names releases, as
    (name, version), that may not be picked. `universe.lacks(name, version)`:
    a file of that release is one upstream doesn't have (`providers.absent`)."""
    say = progress or (lambda _m: None)
    lacks = getattr(universe, "lacks", lambda _name, _version: False)
    result = ReqResult(KeepSet(), Report())
    report = result.report
    for i, target in enumerate(targets, start=1):
        if stop_event is not None and stop_event.is_set():
            break
        say(f"{target.key}: resolving the requirements list ({i}/{len(targets)})")
        exclude: set[tuple[str, str]] = set()
        while (missed := _resolve_target(lines, target, floors, sdists, universe, compile_fn, build_fn, result,
                                         exclude, lacks)) is not None:
            exclude = exclude | {missed}
    report._normalize()
    result.built = sorted(set(result.built))
    return result


def _resolve_target(lines, target, floors, sdists, universe, compile_fn, build_fn, result, exclude, lacks):
    """One target, into `result`. Returns a release to do without, when it was
    picked and the only files that would install aren't there: nothing is in
    `result` then."""
    key = target.key
    report = Report()
    built: list[tuple[str, str]] = []

    def compiled_for(wanted):
        return compile_fn(wanted, target, exclude) if exclude else compile_fn(wanted, target)

    def failed(what, why):
        result.failed.add(key)
        report.unsatisfiable.append((key, what, why))
        settle()

    def settle():
        for name in (*Report._TARGETED, "invalid"):
            getattr(result.report, name).extend(getattr(report, name))
        result.built += built

    compiled = compiled_for(lines)
    if compiled.error is not None:
        return failed("requirements", compiled.error)
    matcher = TagMatcher(target, floors)
    releases: dict[tuple[str, str], tuple[str, list]] = {}
    queue = list(compiled.pins)
    while queue:
        name, version = queue.pop(0)
        if (name, version) in releases:
            continue
        files = _release_files(universe, name, version)
        how, sdist = _how(files, target, matcher)
        release = f"{name}=={version}"
        if how is None:
            if (name, version) not in exclude and lacks(name, version):
                return name, version
            # Its page failed to load or moved since uv read it: publishing
            # without it would ship a list that no longer installs.
            return failed(release, "no file in the index installs on this target")
        releases[(name, version)] = (how, files)
        if sdist is None:
            continue
        report.built_from_source.append((key, release))
        built.append((key, release))
        needs = build_fn(sdist)
        if needs.note:
            report.unknown_deps.append((key, f"{release} build requirements: {needs.note}"))
        if not needs.requires:
            continue
        tools = compiled_for(needs.requires)
        if tools.error is not None:
            return failed(f"{release} build requirements", tools.error)
        queue.extend(pin for pin in tools.pins if pin not in releases)
    settle()
    for how, files in releases.values():
        collect_release(result.keep, target, matcher, files, how, sdists)
    return None
