"""Adversarial proof checks with hand-computable counterexamples.

These fixtures do not ask the planner to invent the expected evidence. Search
integration is checked separately, including the distinction between a budget
stop and a closed component.
"""
from copy import deepcopy
from fractions import Fraction
import importlib
import json

import pytest

from rexa.model import Instance
from rexa.verify import verify


def instance(capacities, demands, start, goal, *, headroom=None, overhead=None,
             costs=None, groups=None, allowed=None, pools=(), links=None):
    dimensions = len(capacities[0])
    payload = {
        "schema_version": 1,
        "name": "checker-counterexample",
        "resources": [f"r{r}" for r in range(dimensions)],
        "hosts": [{"id": f"h{i}", "capacity": list(capacity),
                   "headroom": list(headroom[i]) if headroom else [0] * dimensions}
                  for i, capacity in enumerate(capacities)],
        "workloads": [{"id": f"w{i}", "demand": list(demand),
                       "copy_overhead": list(overhead[i]) if overhead else [0] * dimensions,
                       "move_cost": costs[i] if costs else 1,
                       "anti_affinity": groups[i] if groups else None,
                       "allowed_hosts": [f"h{h}" for h in allowed[i]] if allowed else
                                        [f"h{h}" for h in range(len(capacities))]}
                      for i, demand in enumerate(demands)],
        "start": {f"w{i}": f"h{h}" for i, h in enumerate(start)},
        "goal": {f"w{i}": f"h{h}" for i, h in enumerate(goal)},
        "pools": list(pools),
    }
    if links is not None:
        payload["links"] = [[f"h{a}", f"h{b}"] for a, b in links]
    return Instance.from_dict(payload)


def cert(problem, kind, **fields):
    return {"schema_version": 1, "kind": kind,
            "instance_sha256": problem.fingerprint(), **fields}


def swap(*, staging=False, headroom=False):
    capacities = [[10], [10], [6]] if staging else [[10], [10]]
    return instance(capacities, [[6], [6]], [0, 1], [1, 0],
                    costs=[2, 3], headroom=[[1]] * len(capacities) if headroom else None)


def detour_certificate(problem):
    return cert(problem, "path", level="0", cost=7,
                path=[[0, 1], [2, 1], [2, 0], [1, 0]])


def test_labeled_swap_needs_a_staging_detour_and_cost_counts_repeated_moves():
    problem = swap(staging=True)
    result = verify(problem, detour_certificate(problem))
    assert result.valid and result.cost == 7
    assert result.checked_states == 4 and result.checked_edges == 3
    wrong = detour_certificate(problem)
    wrong["cost"] = 5  # Counting each displaced workload once misses A's second move.
    assert not verify(problem, wrong).valid


def test_feasible_endpoints_do_not_justify_simultaneous_swap_or_noop():
    problem = swap()
    simultaneous = cert(problem, "path", level="0", cost=5, path=[[0, 1], [1, 0]])
    assert not verify(problem, simultaneous).valid
    unchanged = problem.with_goal(problem.start)
    noop = cert(unchanged, "path", level="0", cost=0, path=[[0, 1], [0, 1]])
    assert not verify(unchanged, noop).valid
    noop["path"] = [[0, 1]]
    assert verify(unchanged, noop).valid


def test_copy_overhead_is_reserved_at_source_as_well_as_destination():
    problem = instance([[5], [10]], [[4]], [0], [1], overhead=[[2]])
    path = cert(problem, "path", level="0", path=[[0], [1]], cost=1)
    assert not verify(problem, path).valid  # Source needs 6 although its stable load is 4.
    reverse = problem.with_goal(problem.start)
    reverse = Instance.from_dict({**reverse.to_dict(), "start": {"w0": "h1"}})
    reverse_path = cert(reverse, "path", level="0", path=[[1], [0]], cost=1)
    assert not verify(reverse, reverse_path).valid
    roomy = instance([[6], [10]], [[4]], [0], [1], overhead=[[2]])
    assert verify(roomy, cert(roomy, "path", level="0", path=[[0], [1]], cost=1)).valid


def test_shared_pool_counts_two_copies_and_both_copy_buffers():
    pool = {"id": "rack", "hosts": ["h0", "h1"], "capacity": [6], "headroom": [3]}
    problem = instance([[20], [20]], [[4]], [0], [1], overhead=[[1]], pools=[pool])
    # Peak pool reservation is 4+1 on each host = 10; stable pool load is only 4.
    insufficient = cert(problem, "path", level="1", path=[[0], [1]], cost=1)
    assert not verify(problem, insufficient).valid
    exact = cert(problem, "minimum_headroom", level="4/3", path=[[0], [1]],
                 cost=1, lower_component=[[0]])
    result = verify(problem, exact)
    assert result.valid and result.level == Fraction(4, 3)
    assert json.loads(json.dumps(result.to_dict(), allow_nan=False))["level"] == "4/3"


def test_multidimensional_rigid_pool_cannot_be_fixed_by_cpu_headroom():
    pool = {"id": "rack", "hosts": ["h0", "h1"], "capacity": [20, 7], "headroom": [5, 0]}
    problem = instance([[20, 20], [20, 20]], [[4, 4]], [0], [1],
                       headroom=[[1, 1], [1, 1]], pools=[pool])
    proof = cert(problem, "headroom_unreachable", states=[[0]])
    assert verify(problem, proof).valid  # Two physical copies require 8 rigid memory units.
    fake = cert(problem, "path", level="1000000", path=[[0], [1]], cost=1)
    assert not verify(problem, fake).valid


def test_rational_threshold_requires_strict_sublevel_closure():
    problem = instance([[5], [10]], [[4]], [0], [1],
                       overhead=[[2]], headroom=[[2], [0]])
    exact = cert(problem, "minimum_headroom", level="1/2", path=[[0], [1]],
                 cost=1, lower_component=[[0]])
    assert verify(problem, exact).valid
    too_small = {**exact, "level": "1/3"}
    assert not verify(problem, too_small).valid  # The purported witness is infeasible.
    too_large = {**exact, "level": "3/4"}
    assert not verify(problem, too_large).valid  # Its cut omits an edge below 3/4.
    assert not verify(problem, {**exact, "lower_component": []}).valid
    assert not verify(problem, {**exact, "lower_component": [[0], [1]]}).valid


def test_lower_cut_vertices_must_also_be_strictly_below_threshold():
    problem = instance([[5], [10], [0]], [[4]], [0], [1],
                       overhead=[[2]], headroom=[[2], [0], [8]])
    proof = cert(problem, "minimum_headroom", level="1/2", path=[[0], [1]],
                 cost=1, lower_component=[[0], [2]])
    assert not verify(problem, proof).valid  # Vertex h2 first exists at exactly 1/2.


def test_zero_threshold_uses_nonnegativity_and_empty_lower_certificate():
    problem = swap(staging=True)
    proof = {**detour_certificate(problem), "kind": "minimum_headroom", "lower_component": []}
    assert verify(problem, proof).valid
    assert not verify(problem, {**proof, "lower_component": [[0, 1]]}).valid


def test_minimum_query_rejects_endpoints_that_need_headroom_themselves():
    problem = instance([[3], [3]], [[4]], [0], [1], headroom=[[1], [1]])
    path = cert(problem, "path", level="1", path=[[0], [1]], cost=1)
    assert verify(problem, path).valid
    purported_minimum = {**path, "kind": "minimum_headroom", "lower_component": [[0]]}
    assert not verify(problem, purported_minimum).valid


def test_anti_affinity_counts_distinct_bundles_during_overlap():
    problem = instance([[20], [20], [20]], [[3], [3]], [0, 1], [1, 0],
                       groups=["replicas", "replicas"])
    collision = cert(problem, "path", level="0", path=[[0, 1], [1, 1], [1, 0]], cost=2)
    assert not verify(problem, collision).valid
    detour = cert(problem, "path", level="0", path=[[0, 1], [2, 1], [2, 0], [1, 0]], cost=3)
    assert verify(problem, detour).valid  # The moving bundle does not conflict with its own copy.
    locked = instance([[20], [20]], [[3], [3]], [0, 1], [1, 0],
                      headroom=[[100], [100]], groups=["replicas", "replicas"])
    assert verify(locked, cert(locked, "headroom_unreachable", states=[[0, 1]])).valid


def test_links_and_allowed_hosts_are_checked_separately():
    problem = instance([[10], [10], [10]], [[4]], [0], [1], links=[(0, 2), (1, 2)])
    assert not verify(problem, cert(problem, "path", level="0", path=[[0], [1]], cost=1)).valid
    assert verify(problem, cert(problem, "path", level="0", path=[[0], [2], [1]], cost=2)).valid
    forbidden = instance([[10], [10], [10]], [[4]], [0], [1],
                         allowed=[[0, 1]], links=[(0, 2), (1, 2)])
    assert verify(forbidden, cert(forbidden, "headroom_unreachable", states=[[0]])).valid
    assert not verify(forbidden, cert(forbidden, "path", level="0", path=[[0], [2], [1]], cost=2)).valid


def test_closed_component_cannot_be_an_incomplete_search_frontier():
    problem = swap(staging=True)
    for partial in ([[0, 1]], [[0, 1], [2, 1]]):
        false_proof = cert(problem, "closed_component", level="0", states=partial)
        result = verify(problem, false_proof)
        assert not result.valid and "not closed" in result.message


def test_closed_set_may_include_unreachable_extra_components():
    problem = instance([[3]] * 5, [[1]], [0], [4], links=[(0, 1), (2, 3)])
    # {2,3} cannot be reached from start, but including it does not invalidate a closed cut.
    proof = cert(problem, "closed_component", level="0", states=[[0], [1], [2], [3]])
    assert verify(problem, proof).valid
    assert not verify(problem, {**proof, "states": [[0], [2], [3]]}).valid


def test_closed_proof_rejects_duplicate_or_missing_start_or_included_goal():
    problem = swap()
    proof = cert(problem, "closed_component", level="0", states=[[0, 1]])
    assert verify(problem, proof).valid
    for states in ([[0, 1], [0, 1]], [], [[1, 0]], [[0, 1], [1, 0]]):
        assert not verify(problem, {**proof, "states": states}).valid


def test_component_cut_recomputes_exact_hamming_bound():
    problem = instance([[10], [10], [3]], [[6], [6], [3]], [0, 1, 2], [1, 0, 2],
                       allowed=[[0, 1], [0, 1], [2]])
    proof = cert(problem, "component_cut", level="0", states=[[0, 1, 2]],
                 target=[1, 0, 2], match_bound=1)
    assert verify(problem, proof).valid
    for bound in (0, 2, 3, True, 1.0, -1):
        assert not verify(problem, {**proof, "match_bound": bound}).valid
    assert not verify(problem, {**proof, "target": [0, 1, 2]}).valid


@pytest.mark.parametrize("field,value", [
    ("schema_version", True), ("schema_version", 2),
    ("instance_sha256", "0" * 64), ("kind", "unreachable"),
    ("level", True), ("level", 0.0), ("level", float("nan")),
    ("level", float("inf")), ("level", "-1"), ("level", "1/0"),
    ("cost", True), ("cost", 7.0), ("cost", -1),
    ("path", [[False, 1], [2, 1], [2, 0], [1, 0]]),
    ("path", [[0], [2, 1], [2, 0], [1, 0]]),
    ("path", [[0, 1, 2], [2, 1], [2, 0], [1, 0]]),
    ("path", [[-1, 1], [2, 1], [2, 0], [1, 0]]),
    ("path", [[3, 1], [2, 1], [2, 0], [1, 0]]),
    ("path", [[0, 1], [2, 1], [2, 0]]),
])
def test_malformed_or_mutated_positive_proofs_are_rejected(field, value):
    problem = swap(staging=True)
    proof = detour_certificate(problem)
    proof[field] = value
    assert not verify(problem, proof).valid


def test_unknown_fields_and_wrapped_metadata_cannot_change_authority():
    problem = swap(staging=True)
    proof = detour_certificate(problem)
    assert not verify(problem, {**proof, "solver_says_valid": True}).valid
    missing = deepcopy(proof)
    del missing["cost"]
    assert not verify(problem, missing).valid
    artifact = {"schema_version": 1, "instance": problem.to_dict(), "certificate": proof,
                "result": {"valid": True, "optimal": True}}
    assert not verify(problem, artifact).valid
    assert verify(problem, artifact["certificate"]).valid
    for invalid in (None, [], "proof", 1):
        assert not verify(problem, invalid).valid


def test_verification_budget_counts_witness_and_lower_cut_together():
    problem = instance([[5], [10]], [[4]], [0], [1], overhead=[[2]], headroom=[[2], [0]])
    proof = cert(problem, "minimum_headroom", level="1/2", path=[[0], [1]],
                 cost=1, lower_component=[[0]])
    assert verify(problem, proof, max_states=3).valid
    limited = verify(problem, proof, max_states=2)
    assert not limited.valid and "budget" in limited.message
    for budget in (0, -1, True, 3.0):
        assert not verify(problem, proof, max_states=budget).valid


def test_invalid_direct_instances_are_revalidated_before_json_normalization():
    problem = swap(staging=True)
    proof = detour_certificate(problem)
    object.__setattr__(problem, "start", (False, 1))
    assert not verify(problem, proof).valid
    problem = swap(staging=True)
    proof = detour_certificate(problem)
    object.__setattr__(problem.workloads[0], "move_cost", True)
    assert not verify(problem, proof).valid


def test_checker_is_independent_of_planner_helpers(monkeypatch):
    model = importlib.import_module("rexa.model")
    checker = importlib.import_module("rexa.verify")
    problem = swap(staging=True)
    proof = detour_certificate(problem)

    def forbidden(*args, **kwargs):
        raise AssertionError("checker called a planner helper")

    for name in ("stable_loads", "transition_loads", "state_level", "transition_level",
                 "candidate_neighbors", "neighbors", "migration_cost", "legal_state"):
        monkeypatch.setattr(model, name, forbidden)
    # Reload also catches forbidden helpers captured via a from-import.
    importlib.reload(checker)
    assert checker.verify(problem, proof).valid
    closed = swap()
    assert checker.verify(closed, cert(closed, "closed_component", level="0", states=[[0, 1]])).valid


def test_real_search_certificates_and_budget_status_are_distinct():
    from rexa.search import minimum_headroom, plan

    detour = swap(staging=True)
    found = plan(detour)
    assert found.status == "found" and verify(detour, found.certificate).valid
    stopped = plan(detour, max_states=1)
    assert stopped.status == "unknown" and stopped.certificate is None
    forged = cert(detour, "closed_component", level="0", states=[list(detour.start)])
    assert not verify(detour, forged).valid
    rigid = swap()
    exhausted = plan(rigid)
    assert exhausted.status == "unreachable" and verify(rigid, exhausted.certificate).valid
    never = minimum_headroom(rigid)
    assert never.status == "unreachable" and verify(rigid, never.certificate).valid
    expandable = swap(headroom=True)
    threshold = minimum_headroom(expandable)
    assert threshold.status == "found" and threshold.level == 2
    assert verify(expandable, threshold.certificate).valid
