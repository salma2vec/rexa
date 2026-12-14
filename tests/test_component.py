from pathlib import Path
import pytest
from rexa.component import reachable_component
from rexa.model import load_instance, transition_level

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
