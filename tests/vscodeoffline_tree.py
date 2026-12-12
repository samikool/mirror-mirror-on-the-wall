"""A small vscodeoffline artifacts directory, laid out as its sync.py writes
one: `extensions/<id>/latest.json`, `extensions/<id>/<version>/extension.json`
and the assets beside it (under `<targetPlatform>/` for a platform build),
`installers/<identity>/<quality>/{latest.json,<commit>.json,vscode-<name><suffix>}`,
`updated.json` and `malicious.json`. Every asset's bytes are
`fake_asset_bytes` of its upstream URL, as the fake upstream serves them."""
import json
import pathlib
from pathlib import Path

from vscode_fakes import fake_asset_bytes


def ext_id(ext: dict) -> str:
    return f"{ext['publisher']['publisherName']}.{ext['extensionName']}"


def extension(publisher: str, name: str, versions: list[dict], **fields) -> dict:
    return {"publisher": {"publisherName": publisher, "displayName": publisher.title()},
            "extensionName": name, "displayName": name.title(), "extensionId": f"id-{publisher}-{name}",
            "flags": "validated, public", "statistics": [{"statisticName": "install", "value": 7.0}],
            "versions": versions, **fields}


def version(publisher: str, name: str, ver: str, *, platform: str | None = None, stamp: str = "1700000000000",
            assets=("Microsoft.VisualStudio.Code.Manifest", "Microsoft.VisualStudio.Services.VSIXPackage")) -> dict:
    uri = f"https://{publisher}.gallerycdn.vsassets.io/extensions/{publisher}/{name}/{ver}/{stamp}"
    v = {"version": ver, "flags": "validated", "lastUpdated": "2026-11-01T00:00:00Z", "assetUri": uri,
         "fallbackAssetUri": f"https://{publisher}.gallery.vsassets.io/_apis/public/gallery/publisher/"
                             f"{publisher}/extension/{name}/{ver}/assetbyname",
         "files": [{"assetType": a, "source": f"{uri}/{a}"} for a in assets], "properties": []}
    if platform:
        v["targetPlatform"] = platform
    return v


def build(ident: str, quality: str, commit: str, url: str, *, name: str = "1.100.0", timestamp: int = 1) -> dict:
    """An update-API answer, tagged with where vscodeoffline files it."""
    import hashlib
    return {"identity": ident, "quality": quality, "url": url, "name": name, "version": commit,
            "productVersion": name, "hash": "f" * 40, "timestamp": timestamp,
            "sha256hash": hashlib.sha256(fake_asset_bytes(url)).hexdigest(), "supportsFastUpdate": True}


def _installer_state(b: dict) -> dict:
    """What VSCUpdateDefinition.save_state writes: its attributes, the URL as
    `updateurl`, nothing else from the API answer."""
    return {"identity": b["identity"], "platform": b["identity"], "architecture": None, "buildtype": None,
            "quality": b["quality"], "updateurl": b["url"], "name": b["name"], "version": b["version"],
            "productVersion": b["productVersion"], "hash": b["hash"], "timestamp": b["timestamp"],
            "sha256hash": b["sha256hash"], "supportsFastUpdate": b.get("supportsFastUpdate"),
            "checkedForUpdate": True}


def _write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=4))


def make_tree(root, extensions: list[dict], installers: list[dict], *, updated: str | None,
              malicious: dict | None = None) -> Path:
    """The artifacts directory under `root`. `extensions`: marketplace objects
    whose every version is on disk (the first object per id is latest.json);
    `installers`: `build()`s (the newest per identity/quality is latest.json)."""
    art = Path(root) / "artifacts"
    art.mkdir(parents=True, exist_ok=True)
    for ext in extensions:
        d = art / "extensions" / ext_id(ext)
        if not (d / "latest.json").exists():
            _write_json(d / "latest.json", {"identity": ext_id(ext), "recommended": False, **ext})
        for v in ext["versions"]:
            _write_json(d / v["version"] / "extension.json", {"identity": ext_id(ext), "recommended": False, **ext})
            where = d / v["version"] / v.get("targetPlatform", "")
            for f in v["files"]:
                (where / f["assetType"]).parent.mkdir(parents=True, exist_ok=True)
                (where / f["assetType"]).write_bytes(fake_asset_bytes(f["source"]))
    newest: dict = {}
    for b in installers:
        q = art / "installers" / b["identity"] / b["quality"]
        suffix = pathlib.Path(b["url"]).suffix
        if ".gz" in suffix:
            suffix = "".join(pathlib.Path(b["url"]).suffixes)
        q.mkdir(parents=True, exist_ok=True)
        (q / f"vscode-{b['name']}{suffix}").write_bytes(fake_asset_bytes(b["url"]))
        _write_json(q / f"{b['version']}.json", _installer_state(b))
        key = (b["identity"], b["quality"])
        if key not in newest or b["timestamp"] > newest[key]["timestamp"]:
            newest[key] = b
    for b in newest.values():
        _write_json(art / "installers" / b["identity"] / b["quality"] / "latest.json", _installer_state(b))
    if updated is not None:
        _write_json(art / "updated.json", {"updated": updated})
    _write_json(art / "malicious.json", malicious if malicious is not None else {"malicious": ["bad.ext"]})
    return art
