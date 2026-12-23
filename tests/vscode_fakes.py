"""Replay recorded VS Code upstream answers through httpx.MockTransport."""
import hashlib
import io
import json
import zipfile
from pathlib import Path
from urllib.parse import urlsplit

import httpx

FIX = Path(__file__).parent / "fixtures" / "vscode"


def load(name: str) -> dict:
    return json.loads((FIX / name).read_text())


def _names_in(body: dict) -> list[str]:
    return [c["value"].lower() for c in body["filters"][0]["criteria"] if c["filterType"] == 7]


def fake_asset_bytes(url: str) -> bytes:
    """Deterministic stand-in for a VSIX / asset / build: its own URL, in a
    zip or a manifest where upstream has one."""
    text = f"bytes of {url}"
    if url.endswith((".VSIXPackage", ".VsixSignature")):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr(zipfile.ZipInfo("content", (2026, 1, 1, 0, 0, 0)), text)
        return buf.getvalue()
    return json.dumps({"stands for": text}).encode() if url.endswith(".Code.Manifest") else text.encode()


def answers(name: str) -> list[dict]:
    """A recorded answer's extensions. The hash the gallery states is of the
    real package; this fake serves a stand-in, so it states the stand-in's."""
    exts = load(name)["results"][0]["extensions"]
    for v in (v for e in exts for v in e["versions"]):
        package = next((f["source"] for f in v["files"] if f["assetType"].endswith(".VSIXPackage")), None)
        for p in v.get("properties", []):
            if p["key"].endswith(".VsixSha256") and package:
                p["value"] = hashlib.sha256(fake_asset_bytes(package)).hexdigest()
    return exts


class FakeUpstream:
    def __init__(self):
        self.requests: list[httpx.Request] = []
        self.update_overrides: dict[str, dict | int] = {}
        self.status_queue: list[int] = []
        catalog = {}
        for f in ("top3.json", "names-python.json", "names-deps.json"):
            for ext in answers(f):
                ident = f"{ext['publisher']['publisherName']}.{ext['extensionName']}".lower()
                catalog[ident] = ext
        self.catalog = catalog
        # What a flags-403 (every version) query answers, where recorded.
        self.all_versions = {}
        for ext in answers("names-python-all.json"):
            ident = f"{ext['publisher']['publisherName']}.{ext['extensionName']}".lower()
            self.all_versions[ident] = ext

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.status_queue:
            return httpx.Response(self.status_queue.pop(0))
        url = urlsplit(str(request.url))
        if url.path.endswith("/extensionquery"):
            body = json.loads(request.content)
            wanted = _names_in(body)
            if wanted:
                pool = {**self.catalog, **self.all_versions} if body.get("flags") == 403 \
                    else self.catalog
                exts = [pool[n] for n in wanted if n in pool]
            else:
                size = body["filters"][0]["pageSize"]
                exts = answers("top3.json")[:size]
            total = len(exts)
            return httpx.Response(200, json={"results": [{
                "extensions": exts,
                "resultMetadata": [{"metadataType": "ResultCount",
                                    "metadataItems": [{"name": "TotalCount", "count": total}]}]}]})
        if url.netloc == "update.code.visualstudio.com" and url.path.startswith("/api/update/"):
            ident, quality = url.path.split("/")[3:5]
            override = self.update_overrides.get(ident)
            if isinstance(override, int):
                return httpx.Response(override)
            if override is not None:
                return httpx.Response(200, json=override)
            fixture = FIX / f"update-{ident}-{quality}.json"
            if not fixture.exists():
                return httpx.Response(404)
            data = json.loads(fixture.read_text())
            # The recorded hash is of the real build; this fake serves a
            # stand-in, so answer with the stand-in's hash — as upstream would
            # for the bytes it serves.
            data["sha256hash"] = hashlib.sha256(fake_asset_bytes(data["url"])).hexdigest()
            return httpx.Response(200, json=data)
        if url.netloc == "main.vscode-cdn.net":
            return httpx.Response(200, json=load("malicious.json"))
        return httpx.Response(200, content=fake_asset_bytes(str(request.url)))

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self), follow_redirects=True)
