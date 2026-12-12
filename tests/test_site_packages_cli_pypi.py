"""`mmw site packages` with wheels and sdists: the PyPI drop folder."""
import pytest
from debs import make_deb
from dists import make_wheel
from test_site_pypi_layer import _upstream_tree
from typer.testing import CliRunner

from mmw.cli import app
from mmw.site import home as H
from mmw.site.provider_tree import adopt_provider_tree


def _cli(root, *args):
    return CliRunner().invoke(app, ["site", "packages", *args, "--root", str(root)])


@pytest.fixture
def empty(tmp_path):
    root = tmp_path / "srv"
    H.init_root(root, name="main", set_id="s1", network="oak")
    return root.resolve()


@pytest.fixture
def served(tmp_path, empty):
    from mmw.site.home import root_home
    adopt_provider_tree(root_home(empty), _upstream_tree(tmp_path, "20261102T120000Z"))
    return empty


def test_cli_add_a_wheelhouse(served, tmp_path):
    house = tmp_path / "house"
    wheel = make_wheel(house, "extra", "1.0")
    r = _cli(served, "add", str(house))
    assert r.exit_code == 0, r.output
    assert f"added {wheel.name}" in r.output
    assert wheel.name in (served / "pypi.org/simple/extra/index.html").read_text()


def test_cli_add_on_an_empty_site_creates_pypi(empty, tmp_path):
    wheel = make_wheel(tmp_path / "house", "extra", "1.0")
    r = _cli(empty, "add", str(wheel))
    assert r.exit_code == 0, r.output
    assert "created the PyPI mirror" in r.output
    assert wheel.name in (empty / "pypi.org/simple/extra/index.html").read_text()


def test_cli_list_and_remove_a_wheel(served, tmp_path):
    wheel = make_wheel(tmp_path / "house", "extra", "1.0")
    assert _cli(served, "add", str(wheel)).exit_code == 0
    listed = _cli(served, "list")
    assert listed.exit_code == 0 and f"PyPI  {wheel.name}" in listed.output
    r = _cli(served, "remove", wheel.name, "--repo", "pypi")
    assert r.exit_code == 0, r.output
    assert not (served / "pypi.org/simple/extra").exists()


def test_cli_mixed_debs_and_wheels_needs_repo(served, tmp_path):
    house = tmp_path / "house"
    make_wheel(house, "extra", "1.0")
    make_deb(house, "tool", "1.0")
    r = _cli(served, "add", str(house))
    assert r.exit_code == 2
    assert "pass --repo: debs and wheels go to different repositories" in r.output


def test_cli_debs_alone_still_need_repo(served, tmp_path):
    r = _cli(served, "add", str(make_deb(tmp_path / "debs", "tool", "1.0")))
    assert r.exit_code == 2 and "--repo" in r.output


def test_cli_repo_pypi_with_nothing_to_add_fails(served, tmp_path):
    deb = make_deb(tmp_path / "debs", "tool", "1.0")
    r = _cli(served, "add", str(deb), "--repo", "pypi")
    assert r.exit_code == 1
    assert deb.name in r.output and "nothing added" in r.output
