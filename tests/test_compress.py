import gzip
import lzma

import zstandard

from mmw.core.compress import decompress

DATA = b"the quick brown fox" * 100


def test_gz():
    assert decompress(gzip.compress(DATA), "Packages.gz") == DATA


def test_xz():
    assert decompress(lzma.compress(DATA), "Packages.xz") == DATA


def test_zst():
    compressed = zstandard.ZstdCompressor().compress(DATA)
    assert decompress(compressed, "primary.xml.zst") == DATA


def test_zst_no_content_size_header():
    # Fedora frames omit the content-size header — emulate with a stream writer
    import io
    buf = io.BytesIO()
    with zstandard.ZstdCompressor().stream_writer(buf, closefd=False) as w:
        w.write(DATA)
    assert decompress(buf.getvalue(), "primary.xml.zst") == DATA


def test_passthrough():
    assert decompress(DATA, "Packages") == DATA


def test_decompress_refuses_a_decompression_bomb():
    """Every caller feeds `decompress` bytes from an upstream repository, so an
    unbounded expansion is a denial of service any mirrored repo could inflict
    — a ~1 MB index expanding to tens of GB took the whole sync process with
    it (and, in the TUI, the app)."""
    import lzma

    import pytest

    from mmw.core.compress import DecompressionTooLarge, decompress

    bomb = lzma.compress(b"\0" * (4 << 20))          # 4 MiB of zeros, tiny compressed
    assert len(bomb) < 10_000                        # genuinely expansive
    with pytest.raises(DecompressionTooLarge):
        decompress(bomb, "Packages.xz", limit=1 << 20)
    # ...and is returned intact when it fits.
    assert len(decompress(bomb, "Packages.xz")) == 4 << 20


def test_what_mmw_writes_is_the_same_under_every_python(monkeypatch):
    """Python 3.11 and 3.12 name an operating system in a gzip header, the
    others none: a new Python under mmw made a PyPI point of nothing new."""
    import gzip as gz

    from mmw.providers.pypi import history, records, simple
    from mmw.site import union
    real = gz.compress

    def written(system: int) -> list[bytes]:
        def compress(data, *args, **kwargs):
            out = bytearray(real(data, *args, **kwargs))
            out[9] = system
            return bytes(out)
        monkeypatch.setattr(gz, "compress", compress)
        return [history.dump({}), records.dump({}), union._pack({"a": 1}),
                *simple.shards([{"name": "one"}]).values()]
    old, new = written(3), written(255)
    assert old == new
    assert [gz.decompress(b) for b in new][2] == b'{"a":1}'
