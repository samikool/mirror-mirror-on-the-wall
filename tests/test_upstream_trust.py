"""What sync makes of an upstream it shouldn't take at its word: a Release
its key didn't sign, one older than last time, an index without SHA256, and
a suite that couldn't be recorded. Warned, marked, never a dead end."""
import hashlib
import json

import pytest

import apt_upstream
from apt_upstream import UpstreamRepo
from debs import make_deb
from mmw.commands import history, mirror, verify as verify_cmd
from mmw.core import config, signatures
from mmw.core.pool import Pool
from mmw.core.repository_points import current_repository_points

OLD, NEW = "Thu, 21 Apr 2022 10:00:00 UTC", "Fri, 22 Apr 2022 10:00:00 UTC"


class Mirror:
    def __init__(self, tmp_path, monkeypatch, *, key=True):
        self.tmp, self.n = tmp_path, 0
        monkeypatch.setattr(signatures, "DISTRO_KEYRINGS", ())
        self.up = UpstreamRepo(tmp_path, {("jammy", "main"): [self.deb("1")]})
        self.src = self.up.source(["jammy"])
        if not key:
            self.src = self.src.model_copy(update={"gpg_key": None, "gpg_key_name": None})
        self.cfg = config.Config(settings=config.Settings(mirror_dir=tmp_path / "m"), sources=[self.src],
                                 networks=[config.NetworkConfig(name="lab", root=tmp_path / "pub",
                                                                nginx=False, certs=False)])
        config.save(self.cfg, tmp_path)

    def deb(self, version):
        self.n += 1
        return make_deb(self.tmp / f"d{self.n}", "alpha", version)

    def publish(self, version, date=NEW, signer=None):
        self.up.republish({("jammy", "main"): [self.deb(version)]}, date=date)
        if signer:
            if signer not in [k.name for k in self.up.keyring.list()]:
                self.up.keyring.generate(signer)
            d = self.up.root / "ubuntu/dists/jammy"
            body = (d / "Release").read_bytes()
            (d / "InRelease").write_bytes(self.up.keyring.clearsign(signer, body))
            (d / "Release.gpg").write_bytes(self.up.keyring.detach_sign(signer, body))

    def sync(self):
        return mirror.run(self.tmp)

    def current(self):
        with Pool(self.cfg.settings.mirror_dir, read_only=True) as pool:
            return sorted(p.rsplit("/", 1)[-1] for pid in current_repository_points(pool, self.up.url)
                          for p in pool.point_files(pid) if p.endswith(".deb"))

    def marks(self):
        return [r.marks for r in history.prepare(self.cfg)]


@pytest.fixture
def make(tmp_path, monkeypatch):
    made = []

    def go(**kw):
        made.append(Mirror(tmp_path, monkeypatch, **kw))
        return made[-1]
    yield go
    for m in made:
        m.up.close()


def test_a_release_its_own_key_signed_is_verified_quietly(make, capsys):
    m = make()
    assert m.sync() == 0
    assert "signature" not in "".join(capsys.readouterr())
    assert not any("unverified" in marks for marks in m.marks())


def test_a_release_someone_else_signed_is_mirrored_warned_and_marked(make, capsys):
    m = make()
    m.publish("6.6", signer="mallory")
    assert m.sync() == 0                                    # a warning, never a dead end
    err = capsys.readouterr().err
    assert "jammy" in err and "signature doesn't verify" in err and "gpg_key_url" in err
    assert m.current() == ["alpha_6.6_amd64.deb"]
    assert ["unverified" in marks for marks in m.marks()] == [True]
    assert any("signature" in p for x in verify_cmd.check_points(m.cfg) for p in x.problems)


def test_the_mark_travels_with_the_bundle(make, tmp_path):
    from mmw.commands import bundle
    m = make()
    m.publish("6.6", signer="mallory")
    m.sync()
    assert bundle.run(tmp_path, network="lab", out=tmp_path / "out") == 0
    import tarfile
    [tar] = (tmp_path / "out").glob("*.tar")
    with tarfile.open(tar) as t:
        header = json.loads(t.extractfile(".mmw/manifest.jsonl").readline())
    assert "signature" in json.dumps(header["points"])


def test_the_mark_clears_once_the_right_key_is_set(make):
    m = make()
    m.publish("2", signer="next")
    m.sync()
    assert any("unverified" in marks for marks in m.marks())
    m.src = m.src.model_copy(update={"gpg_key": m.up.keyring.public_armor("next")})
    m.cfg = m.cfg.model_copy(update={"sources": [m.src]})
    config.save(m.cfg, m.tmp)
    assert m.sync() == 0
    assert not any("unverified" in marks for marks in m.marks())


def test_text_outside_the_signature_is_not_covered_by_it(make):
    m = make()
    d = m.up.root / "ubuntu/dists/jammy"
    d.joinpath("InRelease").write_bytes(b"Origin: forged\n" + d.joinpath("InRelease").read_bytes())
    m.sync()
    assert any("unverified" in marks for marks in m.marks())


def test_with_no_key_set_it_says_so_once_and_does_not_mark(make, capsys):
    m = make(key=False)
    assert m.sync() == 0
    said = "".join(capsys.readouterr())
    assert "signature not checked" in said
    assert not any("unverified" in marks for marks in m.marks())
    m.sync()
    assert "signature not checked" not in "".join(capsys.readouterr())


def test_with_no_key_set_the_distro_keyring_is_used(make, tmp_path, monkeypatch, capsys):
    m = make(key=False)
    ring = tmp_path / "distro.gpg"
    ring.write_bytes(m.up.keyring.public_armor("ubuntu").encode())
    monkeypatch.setattr(signatures, "DISTRO_KEYRINGS", (ring,))
    m.sync()
    assert "signature not checked" not in "".join(capsys.readouterr())


def test_one_known_signer_of_several_is_enough(make, tmp_path):
    m = make()
    m.up.keyring.generate("second")
    body = b"Origin: x\n"
    ring = signatures.keyring_from([m.up.key_armor.encode()], tmp_path / "one.gpg")
    both = m.up.keyring.detach_sign("second", body) + b"\n" + m.up.keyring.detach_sign("ubuntu", body)
    assert signatures.check_release({"Release": body, "Release.gpg": both}, ring)[0] == "verified"


def test_an_older_release_never_replaces_a_newer_one(make, capsys):
    m = make()
    m.publish("2", date=NEW)
    m.sync()
    m.publish("1", date=OLD)
    capsys.readouterr()
    assert m.sync() == 0
    said = "".join(capsys.readouterr())
    assert "older Release" in said and "2022-04-21" in said and "mmw history delete" in said
    assert "didn't sync" not in said and "without a new point" not in said
    assert m.current() == ["alpha_2_amd64.deb"]
    assert len(m.marks()) == 2                              # kept in history, ready to publish as of its day


def test_the_older_release_is_taken_once_the_newer_point_is_deleted(make):
    m = make()
    m.publish("2", date=NEW)
    m.sync()
    m.publish("1", date=OLD)
    m.sync()
    assert history.run_delete(m.tmp, m.up.url, "2022-04-22", suite="jammy", yes=True) == 0
    m.sync()
    assert m.current() == ["alpha_1_amd64.deb"]


@pytest.mark.parametrize("field,algo", [("SHA512", "sha512"), ("SHA1", "sha1"), ("MD5sum", "md5")])
def test_an_index_without_sha256_is_mirrored_by_the_hash_it_has(make, monkeypatch, field, algo):
    m = make()
    real = apt_upstream.packages_text

    def packages_text(entries):
        out = real(entries)
        text = out.decode() if isinstance(out, bytes) else out
        lines = [ln for ln in text.splitlines() if not ln.startswith(("SHA256:", "SHA1:", "MD5sum:"))]
        done = []
        for ln in lines:
            if ln.startswith("Filename: "):
                data = (m.up.root / "ubuntu" / ln[10:]).read_bytes()
                digest = "0" * 32 if m.wrong else hashlib.new(algo, data).hexdigest()
                done.append(f"{field}: {digest}")
            done.append(ln)
        text = "\n".join(done) + "\n\n"
        return text.encode() if isinstance(out, bytes) else text
    monkeypatch.setattr(apt_upstream, "packages_text", packages_text)
    m.wrong = False
    m.publish("2")
    assert m.sync() == 0
    assert m.current() == ["alpha_2_amd64.deb"]
    [checked] = verify_cmd._verify_all(m.cfg, m.cfg.settings.mirror_dir, None)
    assert checked.complete and checked.total == 1
    m.wrong = True
    m.publish("3", date="Sat, 23 Apr 2022 10:00:00 UTC")
    assert m.sync() == 1                                    # still checked against what it says
    assert m.current() == ["alpha_2_amd64.deb"]


def test_a_suite_that_could_not_be_recorded_fails_the_sync(make, monkeypatch, capsys):
    from mmw.core import point_check
    m = make()
    monkeypatch.setattr(point_check, "check_suite", lambda *a: ["main/x is unreadable"])
    assert m.sync() == 1
    assert "not recorded" in capsys.readouterr().err


def test_a_key_that_could_not_be_fetched_fails_the_sync(make):
    m = make(key=False)
    m.src = m.src.model_copy(update={"gpg_key_url": f"{m.up.url}/gone.asc"})
    m.cfg = m.cfg.model_copy(update={"sources": [m.src]})
    config.save(m.cfg, m.tmp)
    assert m.sync() == 1
    assert m.current() == ["alpha_1_amd64.deb"]


def test_a_certificate_that_could_not_be_made_fails_the_publish(make, monkeypatch):
    from mmw.commands import certs, publish
    m = make()
    m.sync()
    m.cfg.networks[0].certs = True
    config.save(m.cfg, m.tmp)

    def broken(*_a):
        raise OSError("disk full")
    monkeypatch.setattr(certs, "generate_certs", broken)
    assert publish.run(m.tmp) == 1


def _key_at(m, name, body):
    """The source's key comes from a URL, whose file is `name` holding `body`."""
    m.up.root.joinpath(name).write_bytes(body if isinstance(body, bytes) else body.encode())
    url = f"{m.up.url.removesuffix('/ubuntu')}/{name}"
    _set(m, gpg_key=None, gpg_key_name=None, gpg_key_url=url)


def _set(m, **options):
    m.src = m.src.model_copy(update=options)
    m.cfg = m.cfg.model_copy(update={"sources": [m.src]})
    config.save(m.cfg, m.tmp)


def _keys(m, name):
    return [p.read_bytes() for p in (m.cfg.settings.mirror_dir / "keys").rglob(name)]


@pytest.mark.parametrize("name,stem", [("llvm-snapshot.gpg.key", "llvm-snapshot"), ("postgresql.org.asc", "postgresql.org"),
                                       ("release-2.0.key", "release-2.0"), ("vendor.asc", "vendor")])
def test_a_fetched_key_is_checked_whatever_its_file_is_called(make, capsys, name, stem):
    m = make()
    _key_at(m, name, m.up.key_armor)
    assert m.sync() == 0
    assert len(_keys(m, f"{stem}.gpg")) == 1
    assert "signature" not in "".join(capsys.readouterr())
    m.publish("6.6", signer="mallory")
    assert m.sync() == 0
    assert "signature doesn't verify" in capsys.readouterr().err
    assert any("unverified" in marks for marks in m.marks())


def test_a_named_key_that_is_not_here_is_said(make, capsys):
    m = make()
    _set(m, gpg_key=None, gpg_key_url=f"{m.up.url}/gone.asc")
    assert m.sync() == 1
    assert "signature not checked (its key isn't here)" in capsys.readouterr().err


def test_every_key_of_a_file_is_used_and_shipped(make, capsys):
    from mmw.core.keys import dearmor
    m = make()
    m.up.keyring.generate("next")
    second = m.up.keyring.public_armor("next")
    _key_at(m, "two.asc", m.up.key_armor.rstrip() + "\n" + second)
    m.publish("2", signer="next")
    assert m.sync() == 0
    assert "signature" not in "".join(capsys.readouterr())
    assert _keys(m, "two.gpg") == [dearmor(m.up.key_armor) + dearmor(second)]


def test_a_check_that_cannot_run_never_holds_back_a_sync(make, monkeypatch, capsys):
    m = make()
    assert m.sync() == 0
    broken = "-----BEGIN PGP PUBLIC KEY BLOCK-----\n\nAAAA!!\n-----END PGP PUBLIC KEY BLOCK-----\n"
    _set(m, gpg_key=broken)
    m.publish("2")
    assert m.sync() == 1                                    # the key itself is reported
    assert m.current() == ["alpha_2_amd64.deb"]
    assert "signature not checked (armoured key is not valid base64" in capsys.readouterr().err

    def hangs(*_a, **_kw):
        import subprocess
        raise subprocess.TimeoutExpired("gpgv", 120)
    _set(m, gpg_key=m.up.key_armor)
    m.publish("3", date="Sat, 23 Apr 2022 10:00:00 UTC")
    monkeypatch.setattr(signatures, "gpgv", hangs)
    assert m.sync() == 0
    assert m.current() == ["alpha_3_amd64.deb"]
    assert "timed out" in capsys.readouterr().err


def test_a_web_page_is_no_key_and_never_replaces_one(make, capsys):
    m = make()
    _key_at(m, "vendor.asc", m.up.key_armor)
    assert m.sync() == 0
    _key_at(m, "vendor.asc", "<html>please log in</html>")
    assert m.sync() == 1
    assert "not an OpenPGP public key" in "".join(capsys.readouterr())
    assert _keys(m, "vendor.asc") == [m.up.key_armor.encode()]
    [kept] = (m.cfg.settings.mirror_dir / "upstream").rglob("vendor.asc")
    assert kept.read_bytes() == m.up.key_armor.encode()


def test_a_plus_in_a_file_name_is_quoted_as_apt_does(make, monkeypatch):
    real = apt_upstream._Quiet.translate_path               # S3 reads a raw + as a space
    monkeypatch.setattr(apt_upstream._Quiet, "translate_path", lambda self, p: real(self, p.replace("+", "%20")))
    m = make()
    m.publish("2+ds1")
    assert m.sync() == 0
    assert m.current() == ["alpha_2+ds1_amd64.deb"]


def test_urls_quote_what_a_name_can_hold():
    from mmw.providers.apt import _parse_packages, _parse_packages_flat
    text = "Package: a\nFilename: ./pool/a++_1%3a2#x?y z~1.deb\nSHA256: 00\n"
    [flat] = _parse_packages_flat(text, "https://h/r/")
    assert flat.url == "https://h/r/pool/a%2B%2B_1%253a2%23x%3Fy%20z~1.deb"
    assert flat.repo_path == "pool/a++_1%3a2#x?y z~1.deb"
    [md5] = _parse_packages("Package: a\nFilename: a+b.deb\nMD5sum: 11\n", "https://h/r")
    assert md5.url == "https://h/r/a%2Bb.deb#md5=11"
