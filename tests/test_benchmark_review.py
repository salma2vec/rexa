"""Regression gates for benchmark claims, proof linkage, and timer scope."""
from copy import deepcopy
import csv
from dataclasses import replace
from fractions import Fraction
import json

import pytest

from rexa.benchmark import _checked_optimizer, _checked_result, run_suite
from rexa.milp import EndpointResult
from rexa.model import Host, Instance, Workload
from rexa.search import SearchResult, minimum_headroom, plan
from rexa.verify import verify


def one_bundle(*, linked=True):
    return Instance("report-check", ("memory",),
                    (Host("a", (2,), (1,)), Host("b", (2,), (1,))),
                    (Workload("job", (1,), (0,), 3, (0, 1), None),),
                    (), ((0, 1),) if linked else (), (0,), (1,))


def optimizer_case():
    instance = Instance("optimizer-report-check", ("memory",),
                        (Host("a", (2,), (1,)), Host("b", (2,), (1,))),
                        (Workload("first", (1,), (0,), 2, (0, 1), None),
                         Workload("second", (1,), (0,), 3, (0, 1), None)),
                        (), ((0, 1),), (0, 1), (1, 0))
    target = instance.with_goal((0, 0))
    route = plan(target)
    endpoint = EndpointResult("feasible", (0, 0), 1, 3, 0, 9, "numerical endpoint")
    artifact = {"schema_version": 1, "instance": target.to_dict(),
                "certificate": route.certificate, "result": {"untrusted_metadata": True}}
    integrated = {"status": "found", "reason": "checked route", "level": "0",
                  "endpoint": endpoint.to_dict(), "target_instance": target.to_dict(),
                  "path_artifact": artifact, "cut_artifacts": [], "rounds": 1,
                  "round_log": [], "expanded": route.expanded, "elapsed_seconds": 0.01}
    return instance, integrated


@pytest.mark.parametrize(("query", "status"), [
    ("fixed", "found"), ("fixed", "unreachable"),
    ("headroom", "found"), ("headroom", "unreachable"),
])
def test_search_claim_requires_its_certificate(tmp_path, query, status):
    instance = one_bundle()
    result = SearchResult(status, [], Fraction(0), None, 0, None, "unsupported claim", 0.0)
    with pytest.raises(RuntimeError, match="requires a .* certificate"):
        _checked_result(instance, result, tmp_path, "result", 100, query=query)
    assert not (tmp_path / "result.json").exists()


@pytest.mark.parametrize(("query", "status", "supplied_query"), [
    ("fixed", "found", "headroom"), ("fixed", "unreachable", "headroom"),
    ("headroom", "found", "fixed"), ("headroom", "unreachable", "fixed"),
])
def test_valid_certificate_of_wrong_kind_cannot_support_search_status(tmp_path, query, status, supplied_query):
    instance = one_bundle(linked=status == "found")
    result = plan(instance) if supplied_query == "fixed" else minimum_headroom(instance)
    assert result.status == status and verify(instance, result.certificate).valid
    with pytest.raises(RuntimeError, match="requires a .* certificate"):
        _checked_result(instance, result, tmp_path, "result", 100, query=query)


@pytest.mark.parametrize(("query", "linked"), [
    ("fixed", True), ("fixed", False), ("headroom", True), ("headroom", False),
])
def test_supported_claims_report_independently_verified_cost_and_level(tmp_path, query, linked):
    instance = one_bundle(linked=linked)
    result = plan(instance) if query == "fixed" else minimum_headroom(instance)
    row = _checked_result(instance, result, tmp_path, "result", 100, query=query)
    assert row["verification"]["valid"]
    assert row["level"] == row["verification"]["level"]
    assert row["cost"] == row["verification"]["cost"]
    artifact = json.loads((tmp_path / "result.json").read_text())
    assert artifact["result"]["cost"] == row["verification"]["cost"]


@pytest.mark.parametrize("field", ["cost", "level", "path"])
def test_search_metadata_disagreeing_with_valid_proof_is_an_error(tmp_path, field):
    instance = one_bundle()
    result = plan(instance)
    assert verify(instance, result.certificate).valid
    changes = {"cost": 999, "level": Fraction(1), "path": [instance.start]}
    result = replace(result, **{field: changes[field]})
    with pytest.raises(RuntimeError, match=f"reported {field} differs"):
        _checked_result(instance, result, tmp_path, "result", 100)
    assert not (tmp_path / "result.json").exists()


def test_consistent_higher_level_proof_cannot_be_reported_as_zero_headroom(tmp_path):
    instance = one_bundle()
    result = plan(instance, level=Fraction(1))
    assert verify(instance, result.certificate).valid
    with pytest.raises(RuntimeError, match="requested zero-headroom"):
        _checked_result(instance, result, tmp_path, "fixed", 100)


def test_unknown_search_with_attached_valid_certificate_is_rejected(tmp_path):
    instance = one_bundle()
    result = replace(plan(instance), status="unknown", path=[], cost=None)
    with pytest.raises(RuntimeError, match="unknown search output must not contain a proof"):
        _checked_result(instance, result, tmp_path, "fixed", 100)


def test_found_optimizer_reports_only_checked_endpoint_and_route_values():
    instance, result = optimizer_case()
    checked = _checked_optimizer(instance, result, 100)
    assert checked["active_hosts"] == 1
    assert checked["state"] == [0, 0]
    assert checked["moved_cost"] == 3 and checked["route_cost"] == 3
    assert checked["verification"]["path"]["valid"]
    assert checked["target_instance_sha256"] == instance.with_goal((0, 0)).fingerprint()


@pytest.mark.parametrize("mutation", [
    "missing_artifact", "missing_endpoint", "count", "moved_cost", "objective",
    "endpoint_status", "target_instance", "endpoint_state", "proof_level", "proof_kind",
])
def test_found_optimizer_requires_a_consistent_linked_path(mutation):
    instance, result = optimizer_case()
    if mutation == "missing_artifact":
        result["path_artifact"] = None
    elif mutation == "missing_endpoint":
        result["endpoint"] = None
        result["target_instance"] = None
    elif mutation == "count":
        result["endpoint"]["active_hosts"] = 2
    elif mutation == "moved_cost":
        result["endpoint"]["moved_cost"] = 0
    elif mutation == "objective":
        result["endpoint"]["objective"] = 0
    elif mutation == "endpoint_status":
        result["endpoint"]["status"] = "unknown"
    elif mutation == "target_instance":
        result["target_instance"]["name"] = "another-instance"
    elif mutation == "endpoint_state":
        result["endpoint"].update(state=[1, 1], moved_cost=2, objective=8)
        result["target_instance"] = instance.with_goal((1, 1)).to_dict()
    elif mutation == "proof_level":
        result["path_artifact"]["certificate"]["level"] = "1"
    else:
        result["path_artifact"]["certificate"].update(kind="minimum_headroom", lower_component=[])
    with pytest.raises(RuntimeError):
        _checked_optimizer(instance, result, 100)


def test_valid_path_for_different_model_cannot_support_optimizer_result():
    instance, result = optimizer_case()
    other_payload = deepcopy(result["target_instance"])
    other_payload["hosts"][0]["capacity"] = [3]
    other = Instance.from_dict(other_payload)
    other_route = plan(other)
    assert verify(other, other_route.certificate).valid
    result["path_artifact"]["instance"] = other.to_dict()
    result["path_artifact"]["certificate"] = other_route.certificate
    with pytest.raises(RuntimeError, match="not linked to the requested model"):
        _checked_optimizer(instance, result, 100)


@pytest.mark.parametrize("status", ["unknown", "rejected"])
def test_unchecked_optimizer_candidate_is_not_reported_as_checked_hosts(status):
    instance, result = optimizer_case()
    result.update(status=status, path_artifact=None)
    checked = _checked_optimizer(instance, result, 100)
    assert checked["active_hosts"] is None and checked["state"] is None
    assert checked["moved_cost"] is None and checked["route_cost"] is None
    assert checked["candidate_active_hosts"] == 1 and checked["candidate_state"] == [0, 0]
    assert checked["verification"]["path"] is None


def test_nonfound_status_with_a_path_artifact_is_an_internal_error():
    instance, result = optimizer_case()
    result["status"] = "unknown"
    with pytest.raises(RuntimeError, match="non-found optimizer"):
        _checked_optimizer(instance, result, 100)


def test_cut_proof_for_another_instance_is_not_counted_as_checked_feedback():
    instance, result = optimizer_case()
    other = one_bundle(linked=False)
    closed = plan(other)
    certificate = {**closed.certificate, "kind": "component_cut", "target": [1], "match_bound": 0}
    assert verify(other, certificate).valid
    result["cut_artifacts"] = [{"schema_version": 1, "instance": other.to_dict(),
                                "certificate": certificate, "result": {"checked": True}}]
    with pytest.raises(RuntimeError):
        _checked_optimizer(instance, result, 100)


def test_csv_keeps_unknown_candidates_separate_and_protocol_explains_timers(tmp_path, monkeypatch):
    import rexa.milp as milp

    def unknown_endpoint(*args, **kwargs):
        return EndpointResult("unknown", None, None, None, 1, None, "solver time limit")

    def unknown_optimization(instance, **kwargs):
        state = instance.start
        active = len(set(state))
        objective = (1 + sum(work.move_cost for work in instance.workloads)) * active
        candidate = EndpointResult("feasible", state, active, 0, 0, objective, "candidate only")
        return {"status": "unknown", "reason": "planning budget", "level": "0",
                "endpoint": candidate.to_dict(), "target_instance": instance.with_goal(state).to_dict(),
                "path_artifact": None, "cut_artifacts": [], "rounds": 1,
                "round_log": [], "expanded": 0, "elapsed_seconds": 0.01}

    monkeypatch.setattr(milp, "endpoint", unknown_endpoint)
    monkeypatch.setattr(milp, "optimize_reachable", unknown_optimization)
    inputs = tmp_path / "inputs"
    inputs.mkdir()
    (inputs / "case.json").write_text(json.dumps(one_bundle().to_dict()))
    output = tmp_path / "report"
    summary = run_suite(inputs, output, seeds=0, max_states=100, timeout_seconds=2)
    assert summary["cases"] == 2
    for row in summary["rows"]:
        assert row["optimized"]["active_hosts"] is None
        assert row["optimized"]["candidate_active_hosts"] == 1
    with (output / "summary.csv").open(newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert all(row["checked_hosts"] == "" for row in rows)
    assert all(row["candidate_hosts"] == "1" for row in rows)
    assert all(row["checked_status"] == "unknown" for row in rows)
    protocol = json.loads((output / "protocol.json").read_text())
    assert "search only" in protocol["timing_scope"]["fixed_and_headroom"]
    assert "additional benchmark-boundary recheck" in protocol["timing_scope"]["optimized"]
    assert "twice that value" in protocol["time_budget_scope"]["static_endpoint_and_route"]
    assert "not preempted" in protocol["time_budget_scope"]["optimized"]
