from pathlib import Path
import pytest
from rexa.component import reachable_component
from rexa.model import load_instance, transition_level
from rexa.exact import exact_reachable_optimum
from rexa.model import Instance
from rexa.verify import verify
from copy import deepcopy

EXAMPLES = Path(__file__).parents[1] / "examples"


def test_complete_component_and_reconstructed_routes():
    instance = load_instance(EXAMPLES / "fragmented_swap.json")
    closed = reachable_component(instance, 2)
    assert closed.status == "complete"
    assert len(closed.states) == 4
    for state in closed.states:
        route = closed.path_to(state)
        assert route[0] == instance.start and route[-1] == state
        assert all(transition_level(instance, a, b) <= 2 for a, b in zip(route, route[1:]))


def test_bounded_discovery_retains_witnesses_without_a_closure_claim():
    instance = load_instance(EXAMPLES / "fragmented_swap.json")
    partial = reachable_component(instance, 2, max_states=2)
    assert partial.status == "unknown" and len(partial.states) == 2
    assert all(partial.path_to(s)[-1] == s for s in partial.states)
    with pytest.raises(ValueError):
        partial.path_to((7, 7))


def test_exact_budget_is_complete_and_disconnected_goal_is_irrelevant():
    instance = load_instance(EXAMPLES / "fragmented_swap.json")
    assert reachable_component(instance, 2, max_states=4).status == "complete"
    isolated = reachable_component(instance, 0, max_states=1)
    assert isolated.status == "complete" and isolated.states == (instance.start,)


def test_direct_optimum_consolidates_and_distinguishes_unknown_from_infeasible():
    instance = load_instance(EXAMPLES / "consolidation_open.json")
    result = exact_reachable_optimum(instance)
    assert result["status"] == "optimal" and result["objective"][0] == 2
    assert result["migration_cost"] == 4
    blocked = load_instance(EXAMPLES / "fragmented_swap.json")
    assert exact_reachable_optimum(blocked, drained_hosts=(0,))["status"] == "infeasible"
    assert exact_reachable_optimum(blocked, 2, max_states=1)["status"] == "unknown"
    with pytest.raises(ValueError):
        exact_reachable_optimum(blocked, drained_hosts=(False,))


def test_optimal_endpoint_is_different_from_cheapest_route_goal():
    instance = load_instance(EXAMPLES / "fragmented_swap.json")
    result = exact_reachable_optimum(instance, 2)
    assert result["objective"] == [1, 1]
    assert result["target"] in [[0, 0], [1, 1]]
    assert result["path"][-1] != list(instance.goal)


@pytest.mark.parametrize("level,drains", [(2, ()), (0, (0,)), (2, (0,))])
def test_independent_optimum_and_infeasibility_proofs(level, drains):
    instance = load_instance(EXAMPLES / "fragmented_swap.json")
    artifact = exact_reachable_optimum(instance, level, drained_hosts=drains)["artifact"]
    target = Instance.from_dict(artifact["instance"])
    cert = artifact["certificate"]
    assert verify(target, cert).valid
    entries = len(cert["states"]) + len(cert.get("path", []))
    assert not verify(target, cert, max_states=entries - 1).valid
    tampered = deepcopy(cert)
    tampered["states"].append([999, 999])
    assert not verify(target, tampered).valid


def test_optimum_proof_rejects_better_omitted_neighbors_and_forged_objective():
    instance = load_instance(EXAMPLES / "fragmented_swap.json")
    artifact = exact_reachable_optimum(instance, 2)["artifact"]
    target = Instance.from_dict(artifact["instance"])
    cert = artifact["certificate"]
    for field, value in [("objective", [0, 0]), ("objective", [True, 1]),
                         ("states", [list(instance.start)]), ("drained_hosts", [False])]:
        tampered = deepcopy(cert)
        tampered[field] = value
        assert not verify(target, tampered).valid
    assert exact_reachable_optimum(instance, 2, max_states=1)["artifact"] is None
