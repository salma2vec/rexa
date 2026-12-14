"""Endpoint/oracle comparisons and adversarial solver/cut integration tests."""
from __future__ import annotations

from collections import deque
from fractions import Fraction
from itertools import combinations, product
import json
from types import SimpleNamespace

import numpy as np
import pytest

import rexa.milp as optimization
from rexa.milp import endpoint, optimize_reachable
from rexa.model import Host, Instance, Pool, Workload
from rexa.search import SearchResult
from rexa.verify import verify


def make_instance(capacities, demands, *, start, goal=None, costs=None, allowed=None,
                  affinity=None, overhead=None, headroom=None, pools=(), links=None):
    n, m, dimensions = len(demands), len(capacities), len(capacities[0])
    zeros = (0,) * dimensions
    return Instance(
        "milp-test", tuple(f"r{r}" for r in range(dimensions)),
        tuple(Host(f"h{h}", tuple(capacities[h]),
                   tuple(headroom[h]) if headroom else zeros) for h in range(m)),
        tuple(Workload(f"w{i}", tuple(demands[i]), tuple(overhead[i]) if overhead else zeros,
                       costs[i] if costs else 1,
                       tuple(allowed[i]) if allowed else tuple(range(m)),
                       affinity[i] if affinity else None) for i in range(n)),
        tuple(pools), tuple(combinations(range(m), 2)) if links is None else tuple(links),
        tuple(start), tuple(start if goal is None else goal),
    )


def capacities_hold(instance, loads, level):
    # Test oracle: no planner feasibility or transition helpers.
    for h, host in enumerate(instance.hosts):
        if any(loads[h][r] > host.capacity[r] + level * host.headroom[r]
               for r in range(len(instance.resources))):
            return False
    for pool in instance.pools:
        if any(sum(loads[h][r] for h in pool.hosts) > pool.capacity[r] + level * pool.headroom[r]
               for r in range(len(instance.resources))):
            return False
    return True


def state_feasible(instance, state, level=Fraction(0), drains=()):
    loads = [[0] * len(instance.resources) for _ in instance.hosts]
    occupied = set()
    for i, host in enumerate(state):
        work = instance.workloads[i]
        if host not in work.allowed_hosts or host in drains:
            return False
        if work.anti_affinity is not None:
            key = work.anti_affinity, host
            if key in occupied:
                return False
            occupied.add(key)
        for r, demand in enumerate(work.demand):
            loads[host][r] += demand
    return capacities_hold(instance, loads, level)


def transition_feasible(instance, source, destination, level):
    if not state_feasible(instance, source, level) or not state_feasible(instance, destination, level):
        return False
    changed = [i for i in range(len(source)) if source[i] != destination[i]]
    if len(changed) != 1:
        return False
    moved = changed[0]
    a, b = source[moved], destination[moved]
    if (min(a, b), max(a, b)) not in instance.links:
        return False
    loads = [[0] * len(instance.resources) for _ in instance.hosts]
    occupied = set()
    for i, host in enumerate(source):
        work = instance.workloads[i]
        positions = (a, b) if i == moved else (host,)
        for location in positions:
            if work.anti_affinity is not None:
                key = work.anti_affinity, location
                if key in occupied:
                    return False
                occupied.add(key)
            for r, demand in enumerate(work.demand):
                loads[location][r] += demand + (work.copy_overhead[r] if i == moved else 0)
    return capacities_hold(instance, loads, level)


def reachable_oracle(instance, level=Fraction(0)):
    reached = {instance.start}
    queue = deque([instance.start])
    while queue:
        state = queue.popleft()
        for i in range(len(instance.workloads)):
            for h in range(len(instance.hosts)):
                destination = tuple(h if j == i else current for j, current in enumerate(state))
                if destination not in reached and transition_feasible(instance, state, destination, level):
                    reached.add(destination)
                    queue.append(destination)
    return reached


def objective_pair(instance, state):
    return len(set(state)), sum(work.move_cost for i, work in enumerate(instance.workloads)
                                if state[i] != instance.start[i])


def endpoint_oracle(instance, level=Fraction(0), drains=()):
    states = [state for state in product(range(len(instance.hosts)), repeat=len(instance.workloads))
              if state_feasible(instance, state, level, drains)]
    return min((objective_pair(instance, state) for state in states), default=None)


def solver_vector(instance, state):
    n, m = len(instance.workloads), len(instance.hosts)
    values = np.zeros(n * m + m)
    for i, h in enumerate(state):
        values[i * m + h] = 1
        values[n * m + h] = 1
    return values


def pool_trap():
    return make_instance([(2,), (2,), (2,)], [(1,), (1,), (1,)], start=(0, 1, 2),
                         pools=(Pool("shared", (0, 1, 2), (3,), (1,)),))


def disconnected():
    return make_instance([(2,), (2,), (2,)], [(1,), (1,)], start=(0, 1), goal=(2, 2),
                         links=((0, 1),))


def component_cut(instance):
    states = sorted(reachable_oracle(instance))
    return {"schema_version": 1, "kind": "component_cut", "instance_sha256": instance.fingerprint(),
            "level": "0", "states": [list(s) for s in states], "target": list(instance.goal),
            "match_bound": max(sum(a == b for a, b in zip(s, instance.goal)) for s in states)}


def test_real_milp_lexicographic_objective_matches_full_enumeration():
    instance = make_instance([(3,), (3,), (3,)], [(1,), (1,), (1,)],
                             start=(0, 1, 2), costs=(9, 3, 2))
    result = endpoint(instance)
    assert result.status == "feasible"
    assert result.state == (0, 0, 0)
    assert (result.active_hosts, result.moved_cost) == endpoint_oracle(instance) == (1, 5)
    assert result.objective == 20
    assert result.solver_status == 0
    assert "not independently proved" in result.reason
    json.dumps(result.to_dict(), allow_nan=False)


@pytest.mark.parametrize("level", [Fraction(0), Fraction(1, 2)])
@pytest.mark.parametrize("drains", [(), (2,)])
def test_multiresource_allowed_hosts_affinity_pools_and_drains_match_oracle(level, drains):
    instance = make_instance(
        [(3, 2), (2, 3), (3, 3)], [(2, 1), (1, 2), (1, 1)], start=(0, 1, 2),
        costs=(5, 2, 3), allowed=((0, 1, 2), (1, 2), (0, 1, 2)),
        affinity=("replicas", None, "replicas"), headroom=((2, 0), (2, 0), (2, 0)),
        pools=(Pool("rack", (0, 1), (4, 4), (0, 2)),),
    )
    result = endpoint(instance, level=level, drained_hosts=drains)
    assert result.status == "feasible"
    assert state_feasible(instance, result.state, level, drains)
    assert (result.active_hosts, result.moved_cost) == endpoint_oracle(instance, level, drains)
    if drains:
        assert result.state == (0, 1, 1)


def test_binding_shared_pool_can_make_endpoint_drain_infeasible_without_proving_it():
    instance = make_instance([(2,), (2,), (2,)], [(1,), (1,), (1,)], start=(0, 1, 2),
                             pools=(Pool("rack", (0, 1), (2,), (0,)),))
    assert endpoint_oracle(instance, drains=(2,)) is None
    result = endpoint(instance, drained_hosts=(2,))
    assert result.status == "infeasible_reported"
    assert result.solver_status == 2 and result.state is None
    assert "no independent infeasibility proof" in result.reason


def test_fractional_headroom_is_applied_to_endpoint_constraints():
    instance = make_instance([(1,), (1,)], [(1,), (1,)], start=(0, 1),
                             headroom=((2,), (2,)))
    assert endpoint(instance, drained_hosts=(1,)).status == "infeasible_reported"
    result = endpoint(instance, level=Fraction(1, 2), drained_hosts=(1,))
    assert result.status == "feasible" and result.state == (0, 0)


def test_static_two_host_optimum_is_unreachable_due_to_shared_pool_overlap():
    instance = pool_trap()
    result = endpoint(instance)
    assert result.status == "feasible" and result.active_hosts == 2
    assert state_feasible(instance, result.state)
    assert reachable_oracle(instance) == {instance.start}
    assert result.state not in reachable_oracle(instance)


def test_copy_overhead_is_a_transfer_constraint_not_an_endpoint_demand():
    instance = make_instance([(2,), (2,)], [(1,), (1,)], start=(0, 1), overhead=((1,), (1,)))
    result = endpoint(instance)
    assert result.status == "feasible" and result.active_hosts == 1
    assert reachable_oracle(instance) == {instance.start}


@pytest.mark.parametrize("replacement", [0.5, 1.01, -0.01, np.nan, np.inf])
def test_untrusted_solver_nonbinary_or_nonfinite_output_is_rejected(monkeypatch, replacement):
    instance = make_instance([(2,), (2,)], [(1,), (1,)], start=(0, 1))
    values = solver_vector(instance, (0, 1))
    values[0] = replacement
    monkeypatch.setattr(optimization, "_solve_milp", lambda **kwargs: SimpleNamespace(status=0, x=values))
    result = endpoint(instance)
    assert result.status == "rejected" and result.state is None


@pytest.mark.parametrize("kind", ["capacity", "pool", "affinity", "allowed", "drain"])
def test_exact_postcheck_rejects_constraint_violations_from_a_solver(monkeypatch, kind):
    options = {}
    capacities = [(2,), (2,)]
    if kind == "capacity":
        capacities = [(1,), (1,)]
    elif kind == "pool":
        options["pools"] = (Pool("rack", (0,), (1,), (0,)),)
    elif kind == "affinity":
        options["affinity"] = ("replicas", "replicas")
    elif kind == "allowed":
        options["allowed"] = ((0,), (1,))
    instance = make_instance(capacities, [(1,), (1,)], start=(0, 1), **options)
    values = solver_vector(instance, (0, 0))
    monkeypatch.setattr(optimization, "_solve_milp", lambda **kwargs: SimpleNamespace(status=0, x=values))
    result = endpoint(instance, drained_hosts=(0,) if kind == "drain" else ())
    assert result.status == "rejected" and result.state is None


def test_exact_fraction_check_rejects_numerically_near_feasible_output(monkeypatch):
    instance = make_instance([(1,), (1,)], [(1,), (1,)], start=(0, 1), headroom=((1,), (1,)))
    values = solver_vector(instance, (0, 0))
    monkeypatch.setattr(optimization, "_solve_milp", lambda **kwargs: SimpleNamespace(status=0, x=values))
    almost_one = Fraction(10**12 - 1, 10**12)
    result = endpoint(instance, level=almost_one)
    assert result.status == "rejected"
    assert "exact capacity" in result.reason


@pytest.mark.parametrize("kind", ["shape", "no_assignment", "duplicate_assignment", "activation", "complex"])
def test_solver_assignment_structure_and_activation_are_checked(monkeypatch, kind):
    instance = make_instance([(2,), (2,)], [(1,), (1,)], start=(0, 1))
    values = solver_vector(instance, (0, 1))
    if kind == "shape":
        values = values[:-1]
    elif kind == "no_assignment":
        values[:2] = 0
    elif kind == "duplicate_assignment":
        values[:2] = 1
    elif kind == "activation":
        values[-1] = 0
    else:
        values = values.astype(complex) + 1j
    monkeypatch.setattr(optimization, "_solve_milp", lambda **kwargs: SimpleNamespace(status=0, x=values))
    assert endpoint(instance).status == "rejected"


@pytest.mark.parametrize(("solver_status", "status"), [
    (0, "rejected"), (1, "unknown"), (2, "infeasible_reported"), (3, "unknown"), (4, "unknown"),
])
def test_solver_status_without_assignment_is_never_promoted_to_a_proof(monkeypatch, solver_status, status):
    instance = make_instance([(1,)], [(1,)], start=(0,))
    monkeypatch.setattr(optimization, "_solve_milp", lambda **kwargs: SimpleNamespace(status=solver_status, x=None))
    result = endpoint(instance)
    assert result.status == status and result.objective is None


def test_feasible_time_limited_incumbent_has_exact_recomputed_objective(monkeypatch):
    instance = make_instance([(2,), (2,)], [(1,), (1,)], start=(0, 1), costs=(5, 2))
    values = solver_vector(instance, (0, 0))
    monkeypatch.setattr(optimization, "_solve_milp",
                        lambda **kwargs: SimpleNamespace(status=1, x=values, fun=-99999))
    result = endpoint(instance)
    assert result.status == "feasible" and result.objective == 10
    assert result.moved_cost == 2 and "optimality is unknown" in result.reason


def test_closed_component_hamming_cut_preserves_an_exhaustive_reachable_set():
    instance = disconnected()
    reached = reachable_oracle(instance)
    assert reached == {(0, 0), (0, 1), (1, 0), (1, 1)}
    cut = component_cut(instance)
    assert cut["match_bound"] == 0
    assert verify(instance, cut).valid
    assert all(sum(a == b for a, b in zip(state, cut["target"])) <= cut["match_bound"]
               for state in reached)
    assert endpoint(instance, drained_hosts=(0, 1)).status == "feasible"
    assert endpoint(instance, drained_hosts=(0, 1), cuts=[cut]).status == "infeasible_reported"


@pytest.mark.parametrize("kind", ["bound", "closure", "level", "fingerprint", "artifact"])
def test_invalid_or_wrong_context_cut_is_rejected_before_solving(monkeypatch, kind):
    instance = disconnected()
    cut = component_cut(instance)
    cuts = [cut]
    if kind == "bound":
        cut["match_bound"] = -1
    elif kind == "closure":
        cut["states"] = [list(instance.start)]
    elif kind == "level":
        cut["level"] = "1"
    elif kind == "fingerprint":
        cut["instance_sha256"] = "0" * 64
    else:
        embedded = instance.to_dict()
        embedded["name"] = "different-model"
        cuts = [{"schema_version": 1, "instance": embedded, "certificate": cut,
                 "result": {"checked": True}}]

    def forbidden_solver(**kwargs):
        pytest.fail("invalid cut reached the numerical solver")

    monkeypatch.setattr(optimization, "_solve_milp", forbidden_solver)
    result = endpoint(instance, cuts=cuts)
    assert result.status == "rejected" and "Cut rejected" in result.reason


def test_checked_cut_is_also_checked_against_returned_solver_assignment(monkeypatch):
    instance = disconnected()
    cut = component_cut(instance)
    monkeypatch.setattr(optimization, "_solve_milp",
                        lambda **kwargs: SimpleNamespace(status=0, x=solver_vector(instance, instance.goal)))
    result = endpoint(instance, cuts=[cut])
    assert result.status == "rejected" and "component cut" in result.reason


def test_verified_cut_loop_finds_reachable_three_host_layout_after_static_two_host_targets():
    instance = pool_trap()
    result = optimize_reachable(instance, max_rounds=32, max_states=1000, timeout_seconds=15)
    assert result["status"] == "found", result["reason"]
    assert result["endpoint"]["active_hosts"] == 3
    assert result["endpoint"]["state"] == list(instance.start)
    assert result["cut_artifacts"]
    for artifact in result["cut_artifacts"]:
        model = Instance.from_dict(artifact["instance"])
        assert verify(model, artifact["certificate"]).valid
        cut = artifact["certificate"]
        assert sum(a == b for a, b in zip(instance.start, cut["target"])) <= cut["match_bound"]
    path = result["path_artifact"]
    assert verify(Instance.from_dict(path["instance"]), path["certificate"]).valid
    json.dumps(result, allow_nan=False)


def test_pool_headroom_makes_static_two_host_endpoint_reachable_without_cuts():
    instance = pool_trap()
    result = optimize_reachable(instance, level=Fraction(1), timeout_seconds=10)
    assert result["status"] == "found" and result["endpoint"]["active_hosts"] == 2
    assert result["cut_artifacts"] == []
    artifact = result["path_artifact"]
    assert verify(Instance.from_dict(artifact["instance"]), artifact["certificate"]).valid


def test_cut_loop_keeps_final_solver_infeasibility_distinct_from_a_certificate():
    result = optimize_reachable(disconnected(), drained_hosts=(0, 1), timeout_seconds=10)
    assert result["status"] == "solver_infeasible_reported"
    assert len(result["cut_artifacts"]) == 1 and result["rounds"] == 2
    assert result["path_artifact"] is None
    assert result["target_instance"] is None


def test_unknown_planning_cannot_create_a_cut_even_if_a_certificate_is_attached(monkeypatch):
    instance = pool_trap()
    unknown = SearchResult("unknown", [], Fraction(0), None, 1,
                           {"kind": "closed_component", "states": [list(instance.start)]},
                           "state budget exhausted", 0.0)
    monkeypatch.setattr(optimization, "plan", lambda *args, **kwargs: unknown)

    def forbidden_verification(*args, **kwargs):
        pytest.fail("unknown search output was promoted to proof evidence")

    monkeypatch.setattr(optimization, "_independent_verify", forbidden_verification)
    result = optimize_reachable(instance)
    assert result["status"] == "unknown"
    assert result["cut_artifacts"] == [] and result["path_artifact"] is None


def test_forged_planner_path_is_independently_rejected(monkeypatch):
    instance = pool_trap()

    def bad_plan(target, **kwargs):
        path = [target.start, target.goal]
        cost = sum(work.move_cost for i, work in enumerate(target.workloads)
                   if target.start[i] != target.goal[i])
        certificate = {"schema_version": 1, "kind": "path", "instance_sha256": target.fingerprint(),
                       "level": "0", "path": [list(s) for s in path], "cost": cost}
        return SearchResult("found", path, Fraction(0), cost, 1, certificate, "claimed path", 0.0)

    monkeypatch.setattr(optimization, "plan", bad_plan)
    result = optimize_reachable(instance)
    assert result["status"] == "rejected"
    assert result["path_artifact"] is None and result["cut_artifacts"] == []


def test_unclosed_search_result_cannot_be_promoted_to_a_component_cut(monkeypatch):
    instance = disconnected()

    def bad_search(target, **kwargs):
        certificate = {"schema_version": 1, "kind": "closed_component",
                       "instance_sha256": target.fingerprint(), "level": "0",
                       "states": [list(target.start)]}
        return SearchResult("unreachable", [], Fraction(0), None, 1, certificate,
                            "claimed exhaustion", 0.0)

    monkeypatch.setattr(optimization, "plan", bad_search)
    result = optimize_reachable(instance)
    assert result["status"] == "rejected"
    assert result["cut_artifacts"] == [] and result["path_artifact"] is None


@pytest.mark.parametrize("budget", [{"max_rounds": 0}, {"max_states": 0}, {"timeout_seconds": 0}])
def test_exhausted_optimization_budget_is_unknown_without_cuts(budget):
    result = optimize_reachable(pool_trap(), **budget)
    assert result["status"] == "unknown"
    assert result["cut_artifacts"] == [] and result["rounds"] == 0


def test_zero_endpoint_time_budget_never_invokes_solver(monkeypatch):
    def forbidden_solver(**kwargs):
        pytest.fail("solver called after budget exhaustion")

    monkeypatch.setattr(optimization, "_solve_milp", forbidden_solver)
    assert endpoint(pool_trap(), time_limit=0).status == "unknown"


@pytest.mark.parametrize("drains", [(True,), (-1,), (3,), (0, 0), ("h0",)])
def test_invalid_drain_indices_are_rejected(drains):
    with pytest.raises(ValueError):
        endpoint(pool_trap(), drained_hosts=drains)


def test_optimization_rejects_an_infeasible_initial_state():
    instance = make_instance([(1,), (1,)], [(1,), (1,)], start=(0, 0))
    result = optimize_reachable(instance)
    assert result["status"] == "rejected" and result["rounds"] == 0
