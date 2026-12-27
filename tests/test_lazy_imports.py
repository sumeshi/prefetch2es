"""Check package exports in a fresh process, before pytest imports the ES client."""

from pathlib import Path
import runpy
import subprocess
import sys


def test_json_api_and_cli_defer_elasticsearch_until_presenter_access(tmp_path):
    fixture = Path(__file__).resolve().parents[1] / ".github/artifact_fixture.py"
    source = tmp_path / "inputs"
    create = runpy.run_path(str(fixture))["create_artifact"]
    for name in ("first", "second"):
        create(source / name)
    output = tmp_path / "records.json"
    probe = """
import json
from pathlib import Path
import sys
from unittest.mock import Mock, patch

import prefetch2es as api
from prefetch2es.views.Prefetch2jsonView import entry_point

assert "Prefetch2esPresenter" in dir(api)
assert not hasattr(api, "MissingPresenter")
records = api.prefetch2json(sys.argv[1])
entry_point()
assert records and json.loads(Path(sys.argv[3]).read_bytes()) == records
assert "elasticsearch" not in sys.modules and "elastic_transport" not in sys.modules

# Block the real client even if the package-level override stops working.
with patch.dict(sys.modules, elasticsearch=None):
    api.Prefetch2esPresenter = Mock()
    api.prefetch2es(sys.argv[1])
    api.Prefetch2esPresenter.return_value.bulk_import.assert_called_once_with()
    del api.Prefetch2esPresenter
assert "elasticsearch" not in sys.modules

from prefetch2es import *
assert "Prefetch2esPresenter" not in globals()
from prefetch2es import Prefetch2esPresenter
from prefetch2es.presenters.Prefetch2esPresenter import Prefetch2esPresenter as original
assert api.Prefetch2esPresenter is Prefetch2esPresenter is original
assert "elasticsearch" in sys.modules
"""
    subprocess.run(
        [sys.executable, "-c", probe, str(source), "-o", str(output), "-q", "-m"],
        check=True,
        timeout=30,
    )
