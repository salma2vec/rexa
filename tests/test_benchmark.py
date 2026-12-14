"""The published protocol must retain all cases and unresolved outcomes."""
import json
from pathlib import Path

import pytest

from rexa.benchmark import run_suite
from rexa.model import Instance
from rexa.verify import verify


def test_suite_retains_unknown_control_and_every_requested_seed(tmp_path):
    pytest.importorskip("scipy")
    inputs = tmp_path / "examples"
    inputs.mkdir()
    source = Path(__file__).parents[1] / "examples" / "rational_swap.json"
    (inputs / source.name).write_bytes(source.read_bytes())
    output = tmp_path / "report"
    result = run_suite(inputs, output, seeds=2, max_states=500, timeout_seconds=5)
    assert result["cases"] == 4
    assert [r["name"] for r in result["rows"]] == ["rational_swap", "seed-000", "seed-001", "budget-limit"]
    control = result["rows"][-1]
    assert control["fixed"]["status"] == control["headroom"]["status"] == "unknown"
    for row in result["rows"]:
        for label in ("fixed", "headroom"):
            artifact = json.loads((output / row["directory"] / (label + ".json")).read_text())
            if row[label]["status"] == "unknown":
                assert artifact["certificate"] is None
                assert row[label]["verification"] is None
            else:
                assert verify(Instance.from_dict(artifact["instance"]), artifact["certificate"]).valid
    retained = (output / "summary.json").read_bytes()
    with pytest.raises(ValueError, match="preserve earlier runs"):
        run_suite(inputs, output, seeds=2)
    assert (output / "summary.json").read_bytes() == retained
