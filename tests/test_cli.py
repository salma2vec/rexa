"""End-to-end artifact, exit-code and viewer export behavior."""
import json
import os
from copy import deepcopy
from fractions import Fraction
from pathlib import Path
import subprocess
import sys

import pytest

from rexa import cli


def write_instance(tmp_path, *, capacity=1, headroom=2, name="CLI swap"):
    payload = {
        "schema_version": 1, "name": name, "resources": ["memory"],
        "hosts": [{"id": host, "capacity": [capacity], "headroom": [headroom]}
                  for host in ("left", "right")],
        "workloads": [{"id": work, "demand": [1], "move_cost": 1} for work in ("a", "b")],
        "start": {"a": "left", "b": "right"}, "goal": {"a": "right", "b": "left"},
    }
    path = tmp_path / "instance.json"
    path.write_text(json.dumps(payload))
    return path


def run_cli(*args, expected=0):
    env = os.environ.copy()
    src = str(Path(__file__).resolve().parents[1] / "src")
    env["PYTHONPATH"] = src + os.pathsep + env.get("PYTHONPATH", "")
    result = subprocess.run([sys.executable, "-m", "rexa", *map(str, args)], env=env,
                            capture_output=True, text=True, timeout=30, check=False)
    assert result.returncode == expected, (result.returncode, result.stdout, result.stderr)
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError:
        pytest.fail(f"CLI did not emit one JSON document: {result.stdout!r}; stderr={result.stderr!r}")


def make_proof(tmp_path):
    instance = write_instance(tmp_path)
    output = tmp_path / "headroom.json"
    result = run_cli("headroom", instance, "--output", output)
    assert result["level"] == "1/2"
    assert result["verification"]["valid"] is True
    return instance, output


def test_fixed_plan_emits_checked_path_and_closed_component(tmp_path):
    instance = write_instance(tmp_path)
    blocked = run_cli("plan", instance)
    assert set(blocked) == {"schema_version", "instance", "certificate", "result"}
    assert blocked["result"]["status"] == "unreachable"
    assert blocked["certificate"]["kind"] == "closed_component"
    assert blocked["result"]["verification"]["valid"] is True
    found = run_cli("plan", instance, "--level", "1/2")
    assert found["result"]["status"] == "found"
    assert found["certificate"]["kind"] == "path"
    assert found["certificate"]["cost"] == 2
    assert found["result"]["verification"]["valid"] is True


def test_saved_headroom_artifact_is_complete_and_stdout_is_small(tmp_path):
    instance, output = make_proof(tmp_path)
    saved = json.loads(output.read_text())
    assert set(saved) == {"schema_version", "instance", "certificate", "result"}
    assert saved["certificate"]["kind"] == "minimum_headroom"
    assert saved["certificate"]["level"] == "1/2"
    report = run_cli("verify", output, "--expected-instance", instance)
    assert report["valid"] is True
    assert report["level"] == "1/2"
    other_output = tmp_path / "other.json"
    summary = run_cli("headroom", instance, "--output", other_output)
    assert "instance" not in summary and "certificate" not in summary
    assert summary["output"] == str(other_output)


def test_mutated_cost_rejected_even_when_metadata_claims_valid(tmp_path):
    instance, output = make_proof(tmp_path)
    artifact = json.loads(output.read_text())
    artifact["certificate"]["cost"] += 1
    artifact["result"] = {"status": "found", "verification": {"valid": True}}
    output.write_text(json.dumps(artifact))
    result = run_cli("verify", output, "--expected-instance", instance, expected=1)
    assert result["valid"] is False
    assert result["status"] == "rejected"


def test_metadata_has_no_verification_authority(tmp_path):
    _, output = make_proof(tmp_path)
    artifact = json.loads(output.read_text())
    artifact["result"] = {"verification": {"valid": False}, "arbitrary": "untrusted metadata"}
    output.write_text(json.dumps(artifact))
    assert run_cli("verify", output)["valid"] is True


def test_expected_instance_mismatch_is_rejection(tmp_path):
    instance, output = make_proof(tmp_path)
    changed = json.loads(instance.read_text())
    changed["hosts"][0]["capacity"][0] += 1
    expected = tmp_path / "different.json"
    expected.write_text(json.dumps(changed))
    result = run_cli("verify", output, "--expected-instance", expected, expected=1)
    assert result["valid"] is False
    assert "fingerprint" in result["message"]


@pytest.mark.parametrize("mutation", ["wrapper_field", "schema_bool", "duplicate", "nested_duplicate", "nonfinite"])
def test_malformed_artifacts_are_input_errors(tmp_path, mutation):
    _, output = make_proof(tmp_path)
    artifact = json.loads(output.read_text())
    if mutation == "wrapper_field":
        artifact["trusted"] = True
    elif mutation == "schema_bool":
        artifact["schema_version"] = True
    text = json.dumps(artifact)
    if mutation == "duplicate":
        text = text.replace('"schema_version": 1', '"schema_version": 1, "schema_version": 1', 1)
    elif mutation == "nested_duplicate":
        text = text.replace('"result": {', '"result": {"duplicate": 1, "duplicate": 2,', 1)
    elif mutation == "nonfinite":
        text = text.replace('"result": {', '"result": {"nonfinite": NaN,', 1)
    output.write_text(text)
    result = run_cli("verify", output, expected=2)
    assert result["status"] == "invalid_input"


def test_unknown_search_emits_no_certificate_and_uses_exit_three(tmp_path):
    instance = write_instance(tmp_path)
    output = tmp_path / "unknown.json"
    summary = run_cli("headroom", instance, "--max-states", 1, "--output", output, expected=3)
    artifact = json.loads(output.read_text())
    assert summary["status"] == "unknown"
    assert artifact["certificate"] is None
    assert artifact["result"]["verification"] is None
    assert run_cli("verify", output, expected=1)["valid"] is False


def test_topology_html_attaches_only_a_checked_matching_path(tmp_path):
    instance, proof = make_proof(tmp_path)
    html = tmp_path / "graph.html"
    output = tmp_path / "topology.json"
    summary = run_cli("topology", instance, "--certificate", proof,
                      "--html", html, "--output", output)
    result = json.loads(output.read_text())
    assert summary["critical_level"] == "1/2"
    assert "states" not in summary
    assert result["path_verification"]["valid"] is True
    assert result["critical_level"] == "1/2"
    assert "Copy overlap" in html.read_text()
    unknown = run_cli("topology", instance, "--max-states", 0, expected=3)
    assert unknown["critical_level"] is None
    assert unknown["connection_status"] == "unresolved"


def test_topology_rejects_bad_proof_before_creating_html(tmp_path):
    instance, proof = make_proof(tmp_path)
    artifact = json.loads(proof.read_text())
    artifact["certificate"]["level"] = "0"
    proof.write_text(json.dumps(artifact))
    html = tmp_path / "bad.html"
    result = run_cli("topology", instance, "--certificate", proof, "--html", html, expected=1)
    assert result["valid"] is False
    assert not html.exists()


def test_input_size_limit_precedes_json_loading(tmp_path):
    oversized = tmp_path / "oversized.json"
    with oversized.open("wb") as stream:
        stream.truncate(cli.MAX_INPUT_BYTES + 1)
    result = run_cli("verify", oversized, expected=2)
    assert "32 MiB" in result["error"]


@pytest.mark.parametrize("extra", [["--level", "-1"], ["--max-states", "0"],
                                   ["--timeout", "nan"], ["--unknown-option"]])
def test_argument_errors_emit_json(tmp_path, extra):
    instance = write_instance(tmp_path)
    assert run_cli("plan", instance, *extra, expected=2)["status"] == "invalid_input"


def test_generated_certificate_is_checked_before_output(tmp_path, monkeypatch, capsys):
    from rexa.search import plan as real_plan
    instance_path = write_instance(tmp_path)
    instance = cli._read_instance(instance_path)
    bad = real_plan(instance, level="1/2")
    bad.certificate["cost"] += 1
    monkeypatch.setattr(cli, "plan", lambda *args, **kwargs: bad)
    destination = tmp_path / "must-not-exist.json"
    assert cli.main(["plan", str(instance_path), "--level", "1/2", "--output", str(destination)]) == 1
    assert json.loads(capsys.readouterr().out)["valid"] is False
    assert not destination.exists()


def test_benchmark_wiring_uses_output_directory_and_small_stdout(tmp_path, monkeypatch, capsys):
    import rexa.benchmark
    write_instance(tmp_path)
    calls = []

    def fake_suite(examples, output, **kwargs):
        calls.append((examples, output, kwargs))
        return {"cases": 2, "rows": [{"raw": "not printed"}],
                "fixed_statuses": {"unknown": 1, "found": 1},
                "all_emitted_certificates_verified": True}

    monkeypatch.setattr(rexa.benchmark, "run_suite", fake_suite)
    output = tmp_path / "new-run"
    assert cli.main(["bench", "--examples", str(tmp_path), "--output", str(output),
                     "--seeds", "0", "--max-states", "42", "--timeout", "3"]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert "rows" not in printed and "protocol" not in printed
    assert printed["status"] == "complete"
    assert printed["fixed_statuses"]["unknown"] == 1
    assert calls == [(str(tmp_path), str(output),
                      {"seeds": 0, "max_states": 42, "timeout_seconds": 3.0})]
    assert not output.exists()


def test_optimize_cli_reaches_a_checked_drained_endpoint(tmp_path):
    pytest.importorskip("scipy.optimize")
    instance = write_instance(tmp_path, capacity=2, headroom=0)
    output = tmp_path / "optimization.json"
    summary = run_cli("optimize", instance, "--drain", "right", "--output", output)
    result = json.loads(output.read_text())
    assert summary["status"] == "found"
    assert summary["path_verified"] is True
    assert result["endpoint"]["active_hosts"] == 1
    assert result["endpoint"]["state"] == [0, 0]
    artifact = result["path_artifact"]
    assert artifact["result"]["verification"]["valid"] is True
    assert artifact["certificate"]["kind"] == "path"
    assert artifact["certificate"]["cost"] == 1


def test_optimization_round_limit_remains_unknown(tmp_path):
    instance = write_instance(tmp_path)
    result = run_cli("optimize", instance, "--max-rounds", 0, expected=3)
    assert result["status"] == "unknown"
    assert result["path_artifact"] is None


def test_unknown_drain_host_is_an_input_error(tmp_path):
    instance = write_instance(tmp_path)
    result = run_cli("optimize", instance, "--drain", "not-a-host", expected=2)
    assert result["status"] == "invalid_input"


@pytest.mark.parametrize("command", ["plan", "headroom"])
@pytest.mark.parametrize("mutation", ["level", "cost", "path", "missing_level", "missing_cost", "missing_path", "bool_host"])
def test_search_rejects_result_metadata_that_disagrees_with_valid_proof(
        tmp_path, monkeypatch, capsys, command, mutation):
    from rexa.search import minimum_headroom, plan
    instance_path = write_instance(tmp_path)
    instance = cli._read_instance(instance_path)
    result = plan(instance, level="1/2") if command == "plan" else minimum_headroom(instance)
    assert cli.verify(instance, result.certificate).valid
    if mutation == "level":
        result.level = Fraction(1)
    elif mutation == "cost":
        result.cost += 1
    elif mutation == "path":
        result.path = [instance.start, instance.goal]
    elif mutation == "missing_level":
        result.level = None
    elif mutation == "missing_cost":
        result.cost = None
    elif mutation == "missing_path":
        result.path = None
    elif mutation == "bool_host":
        result.path = [list(state) for state in result.path]
        result.path[0][0] = False
    monkeypatch.setattr(cli, "plan" if command == "plan" else "minimum_headroom",
                        lambda *args, **kwargs: result)
    output = tmp_path / "must-not-exist.json"
    args = [command, str(instance_path), "--output", str(output)]
    if command == "plan":
        args += ["--level", "1/2"]
    assert cli.main(args) == 1
    assert json.loads(capsys.readouterr().out)["valid"] is False
    assert not output.exists()


@pytest.mark.parametrize("field", ["level", "cost", "path", "missing_cost"])
def test_serialized_search_metadata_is_also_bound_to_the_checked_proof(
        tmp_path, monkeypatch, capsys, field):
    from rexa.search import plan
    instance_path = write_instance(tmp_path)
    instance = cli._read_instance(instance_path)
    result = plan(instance, level="1/2")
    metadata = result.to_dict()
    if field == "missing_cost":
        del metadata["cost"]
    else:
        metadata[field] = {"level": "1", "cost": 999, "path": []}[field]
    result.to_dict = lambda: metadata
    monkeypatch.setattr(cli, "plan", lambda *args, **kwargs: result)
    assert cli.main(["plan", str(instance_path), "--level", "1/2"]) == 1
    assert json.loads(capsys.readouterr().out)["valid"] is False


def test_valid_path_at_the_wrong_requested_level_is_rejected(tmp_path, monkeypatch, capsys):
    from rexa.search import plan
    instance_path = write_instance(tmp_path)
    instance = cli._read_instance(instance_path)
    result = plan(instance, level=1)
    assert cli.verify(instance, result.certificate).valid
    monkeypatch.setattr(cli, "plan", lambda *args, **kwargs: result)
    assert cli.main(["plan", str(instance_path), "--level", "1/2"]) == 1
    assert "requested level" in json.loads(capsys.readouterr().out)["message"]


def test_unreachable_headroom_cannot_display_a_finite_threshold(tmp_path, monkeypatch, capsys):
    from rexa.search import minimum_headroom
    instance_path = write_instance(tmp_path, headroom=0)
    instance = cli._read_instance(instance_path)
    result = minimum_headroom(instance)
    assert result.status == "unreachable"
    assert cli.verify(instance, result.certificate).valid
    result.level = Fraction(0)
    monkeypatch.setattr(cli, "minimum_headroom", lambda *args, **kwargs: result)
    assert cli.main(["headroom", str(instance_path)]) == 1
    assert json.loads(capsys.readouterr().out)["valid"] is False


def good_optimization_result(instance, *, include_cut=False):
    """A real checked route with independently adjustable presentation metadata."""
    from rexa.search import plan
    goal = instance.start if include_cut else (0,) * len(instance.workloads)
    target = instance.with_goal(goal)
    route = plan(target, level=0)
    assert route.status == "found"
    active = len(set(goal))
    moved = sum(work.move_cost for i, work in enumerate(instance.workloads) if goal[i] != instance.start[i])
    endpoint = {"status": "feasible", "state": list(goal), "active_hosts": active,
                "moved_cost": moved, "solver_status": 0,
                "objective": (1 + sum(work.move_cost for work in instance.workloads)) * active + moved,
                "reason": "test endpoint metadata"}
    artifact = {"schema_version": 1, "instance": target.to_dict(), "certificate": route.certificate,
                "result": {"endpoint": deepcopy(endpoint), "search": route.to_dict()}}
    result = {"status": "found", "reason": "test checked route", "level": "0",
              "endpoint": endpoint, "target_instance": target.to_dict(), "path_artifact": artifact,
              "cut_artifacts": [], "rounds": 1, "round_log": [], "expanded": route.expanded}
    if include_cut:
        blocked = plan(instance, level=0)
        assert blocked.status == "unreachable"
        states = blocked.certificate["states"]
        cut = {"schema_version": 1, "kind": "component_cut", "instance_sha256": instance.fingerprint(),
               "level": "0", "states": states, "target": list(instance.goal),
               "match_bound": max(sum(a == b for a, b in zip(state, instance.goal)) for state in states)}
        assert cli.verify(instance, cut).valid
        result["cut_artifacts"].append({"schema_version": 1, "instance": instance.to_dict(),
                                        "certificate": cut, "result": {}})
    return result


@pytest.mark.parametrize("mutation", [
    "result_level", "path_level", "endpoint_state", "bool_state", "active_hosts", "moved_cost",
    "bool_moved_cost", "objective", "missing_endpoint", "missing_active_hosts", "missing_target",
    "different_target", "drain", "nested_endpoint", "nested_search_cost", "nested_search_path",
])
def test_optimization_rejects_presentation_conflicting_with_checked_path(
        tmp_path, monkeypatch, capsys, mutation):
    import rexa.milp
    instance_path = write_instance(tmp_path, capacity=2, headroom=0)
    instance = cli._read_instance(instance_path)
    result = good_optimization_result(instance)
    args = ["optimize", str(instance_path)]
    if mutation == "result_level":
        result["level"] = "1"
    elif mutation == "path_level":
        result["path_artifact"]["certificate"]["level"] = "1"
        assert cli.verify(instance.with_goal((0, 0)), result["path_artifact"]["certificate"]).valid
    elif mutation == "endpoint_state":
        result["endpoint"]["state"] = [1, 1]
    elif mutation == "bool_state":
        result["endpoint"]["state"] = [False, False]
    elif mutation == "active_hosts":
        result["endpoint"]["active_hosts"] = 2
    elif mutation == "moved_cost":
        result["endpoint"]["moved_cost"] = 0
    elif mutation == "bool_moved_cost":
        result["endpoint"]["moved_cost"] = True
    elif mutation == "objective":
        result["endpoint"]["objective"] += 1
    elif mutation == "missing_endpoint":
        del result["endpoint"]
    elif mutation == "missing_active_hosts":
        del result["endpoint"]["active_hosts"]
    elif mutation == "missing_target":
        result["target_instance"] = None
    elif mutation == "different_target":
        result["target_instance"] = instance.with_goal((1, 1)).to_dict()
    elif mutation == "drain":
        args += ["--drain", "left"]
    elif mutation == "nested_endpoint":
        result["path_artifact"]["result"]["endpoint"]["active_hosts"] = 2
    elif mutation == "nested_search_cost":
        result["path_artifact"]["result"]["search"]["cost"] += 1
    elif mutation == "nested_search_path":
        result["path_artifact"]["result"]["search"]["path"] = []
    monkeypatch.setattr(rexa.milp, "optimize_reachable", lambda *args, **kwargs: result)
    output = tmp_path / "must-not-exist.json"
    assert cli.main([*args, "--output", str(output)]) == 1
    assert json.loads(capsys.readouterr().out)["valid"] is False
    assert not output.exists()


def test_optimization_checks_cut_level_and_accepts_consistent_cut_metadata(tmp_path, monkeypatch, capsys):
    import rexa.milp
    instance_path = write_instance(tmp_path, capacity=1, headroom=0)
    instance = cli._read_instance(instance_path)
    result = good_optimization_result(instance, include_cut=True)
    monkeypatch.setattr(rexa.milp, "optimize_reachable", lambda *args, **kwargs: deepcopy(result))
    assert cli.main(["optimize", str(instance_path)]) == 0
    assert json.loads(capsys.readouterr().out)["path_artifact"]["result"]["verification"]["valid"] is True
    result["cut_artifacts"][0]["certificate"]["level"] = "1"
    assert cli.verify(instance, result["cut_artifacts"][0]["certificate"]).valid
    assert cli.main(["optimize", str(instance_path)]) == 1
    rejected = json.loads(capsys.readouterr().out)
    assert rejected["valid"] is False
    assert "level" in rejected["message"]
