import json
from rexa.cli import main
from rexa.composition_benchmark import independent_islands


def test_compose_cli_roundtrip_and_offline_inspector(tmp_path, capsys):
    source = tmp_path / "instance.json"
    proof = tmp_path / "proof.json"
    html = tmp_path / "factors.html"
    source.write_text(json.dumps(independent_islands(3).to_dict()))
    assert main(["compose", "headroom", str(source), "--output", str(proof), "--html", str(html)]) == 0
    assert main(["verify", str(proof), "--expected-instance", str(source)]) == 0
    assert "does not enumerate the global graph" in html.read_text()
    assert main(["compose", "optimize", str(source), "--level", "2", "--output", str(proof)]) == 0
    assert main(["verify", str(proof)]) == 0
    assert main(["compose", "headroom", str(source), "--drain", "h0"]) == 2
    assert main(["compose", "headroom", str(source), "--max-states", "1"]) == 3


def test_compose_query_constraint_and_unknown_proof_are_checked(tmp_path):
    source = tmp_path / "instance.json"; proof = tmp_path / "proof.json"
    source.write_text(json.dumps(independent_islands(2).to_dict()))
    assert main(["compose", "optimize", str(source), "--drain", "h0", "--output", str(proof)]) == 0
    data = json.loads(proof.read_text()); data["certificate"]["drained_hosts"] = []
    proof.write_text(json.dumps(data))
    assert main(["verify", str(proof)]) == 1
