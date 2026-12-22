"""Run acceptance scenarios: python tests/acceptance/run.py [-j N] [NAME-PREFIX ...]"""
import concurrent.futures as cf
import importlib
import os
import re
import shutil
import sys
import time
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import lab  # noqa: E402

MODULES = ["scen_abc"] + [m for m in ("scen_de", "scen_fg") if (Path(__file__).parent / f"{m}.py").exists()]


def scenarios() -> dict:
    out = {}
    for m in MODULES:
        out.update(importlib.import_module(m).SCENARIOS)
    return out


def one(name: str, again: bool = False):
    base = lab.RUNS / re.sub(r"[^A-Za-z0-9.]+", "-", name)
    shutil.rmtree(base, ignore_errors=True)
    base.mkdir(parents=True)
    t = time.monotonic()
    try:
        scenarios()[name](base)
        err = ""
    except lab.Crashed as e:
        if not again:
            print(f"     {name}: {str(e).splitlines()[0]} — run again", flush=True)
            return one(name, again=True)
        err = str(e)
    except lab.Failed as e:
        err = str(e) + "\n-- at " + traceback.format_exc().split("lab.Failed")[0][-900:]
    except Exception:
        err = "HARNESS: " + traceback.format_exc()
    if err:
        (base / "result.txt").write_text(err)
    elif not os.environ.get("KEEP"):
        shutil.rmtree(base)
    return name, err, time.monotonic() - t


def main():
    args = sys.argv[1:]
    jobs = 5
    if args[:1] == ["-j"]:
        jobs, args = int(args[1]), args[2:]
    names = [n for n in scenarios() if not args or any(n.startswith(a) for a in args)]
    names.sort(key=lambda n: not n.startswith("F"))          # the long ones first: nothing trails at the end
    bad = []
    with cf.ProcessPoolExecutor(jobs, max_tasks_per_child=1) as ex:
        for f in cf.as_completed([ex.submit(one, n) for n in names]):
            name, err, took = f.result()
            print(f"{'FAIL' if err else 'ok  '} {name}  {took:.0f}s", flush=True)
            if err:
                bad.append((name, err))
    for name, err in sorted(bad):
        print(f"\n===== {name}\n{err[:3500]}")
    print(f"\n{len(names) - len(bad)}/{len(names)} passed")
    sys.exit(bool(bad))


if __name__ == "__main__":
    main()
