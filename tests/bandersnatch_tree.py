"""Build small bandersnatch mirrors on disk for adoption tests."""
import hashlib
import os
from html import escape
from pathlib import Path


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def package_path(filename: str, data: bytes) -> str:
    h = sha(data)
    return f"{h[:2]}/{h[2:4]}/{h[4:]}/{filename}"


def make_tree(root: Path, projects: dict[str, list[tuple[str, bytes]]], *, json=True, html=True,
              v1_json=False, hash_index=False, metadata=True, requires_python=">=3.8", yanked=None,
              mtime: float = 1_700_000_000) -> Path:
    """`projects`: name → [(filename, bytes)]. `yanked`: filename → reason ("" for bare)."""
    import json as jsonlib
    root = Path(root)
    web = root / "web"
    (web / "packages").mkdir(parents=True, exist_ok=True)
    yanked = yanked or {}
    for name, files in projects.items():
        rows = []
        for filename, data in files:
            rel = package_path(filename, data)
            f = web / "packages" / rel
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_bytes(data)
            meta = b"Metadata-Version: 2.1\nName: " + name.encode() + b"\n"
            if metadata and filename.endswith(".whl"):
                (f.parent / (filename + ".metadata")).write_bytes(meta)
            rows.append((filename, data, rel, meta))
        simple = web / "simple" / (name[0] if hash_index else "") / name
        simple.mkdir(parents=True, exist_ok=True)
        if html:
            anchors = []
            for filename, data, rel, meta in rows:
                attrs = f' data-requires-python="{escape(requires_python)}"'
                if filename in yanked:
                    attrs += f' data-yanked="{escape(yanked[filename])}"'
                if metadata and filename.endswith(".whl"):
                    attrs += f' data-dist-info-metadata="sha256={sha(meta)}"'
                anchors.append(f'<a href="../../packages/{rel}#sha256={sha(data)}"{attrs}>{filename}</a><br/>')
            (simple / "index.html").write_text("<!DOCTYPE html><html><body>\n" + "\n".join(anchors) + "\n</body></html>\n")
        if v1_json:
            (simple / "index.v1_json").write_text(jsonlib.dumps({"meta": {"api-version": "1.0"}, "name": name, "files": [
                {"filename": fn, "url": f"../../packages/{rel}", "hashes": {"sha256": sha(d)},
                 "requires-python": requires_python, "yanked": yanked.get(fn, False),
                 **({"core-metadata": {"sha256": sha(m)}} if metadata and fn.endswith(".whl") else {})}
                for fn, d, rel, m in rows]}))
        if json:
            (web / "json").mkdir(exist_ok=True)
            urls = [{"filename": fn, "url": f"https://files.pythonhosted.org/packages/{rel}",
                     "digests": {"sha256": sha(d)}, "size": len(d), "requires_python": requires_python,
                     "yanked": fn in yanked, "yanked_reason": yanked.get(fn) or None,
                     "upload_time_iso_8601": "2026-10-01T08:00:00.000000Z"} for fn, d, rel, m in rows]
            (web / "json" / name).write_text(jsonlib.dumps({"info": {"name": name}, "urls": urls,
                                                            "releases": {"1.0": urls}}))
    (root / "status").write_text("1234\n")
    os.utime(root / "status", (mtime, mtime))
    return root
