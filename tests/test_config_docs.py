"""docs/configuration.md is what its generator writes. The generator is kept
outside the repository, so elsewhere there is nothing to compare."""
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
TOOL = ROOT / "docs/tools/gen_config_docs.py"


@pytest.mark.skipif(not TOOL.exists(), reason="the generator isn't here")
def test_the_configuration_page_is_as_generated(tmp_path):
    tool = tmp_path / "docs/tools" / TOOL.name
    tool.parent.mkdir(parents=True)
    tool.write_bytes(TOOL.read_bytes())
    subprocess.run([sys.executable, str(tool)], check=True, capture_output=True)
    assert (tmp_path / "docs/configuration.md").read_text() == (ROOT / "docs/configuration.md").read_text()
