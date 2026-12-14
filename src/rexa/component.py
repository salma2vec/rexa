"""Enumerate a reachable component without confusing a frontier with a proof."""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from fractions import Fraction
import time

from .model import Instance, State, legal_state, neighbors, parse_level
from .search import _budget, _path


@dataclass
class Component:
    status: str
    states: tuple[State, ...]
    predecessor: dict[State, State]
    expanded: int
    level: Fraction
    reason: str

    def path_to(self, state: State) -> list[State]:
        if state not in self.states:
            raise ValueError("state was not discovered")
        return _path(self.predecessor, state)


def reachable_component(instance: Instance, level=0, *, max_states=100000,
                        timeout_seconds=30) -> Component:
    """Breadth-first discovery; ``complete`` alone asserts closed reachability.

    Routes minimize move count, not weighted migration cost. A bounded partial
    component can supply feasible witnesses but cannot justify an optimum.
    """
    level = parse_level(level)
    _, deadline = _budget(max_states, timeout_seconds)
    if not legal_state(instance, instance.start, level):
        raise ValueError("start is not stable-feasible at the requested level")
    discovered = {instance.start}
    pending = deque([instance.start])
    predecessor = {}
    expanded = 0

    def result(status, reason):
        return Component(status, tuple(sorted(discovered)), predecessor, expanded, level, reason)

    while pending:
        if time.perf_counter() >= deadline:
            return result("unknown", "time budget reached; component closure is unresolved")
        state = pending.popleft()
        for successor, _ in neighbors(instance, state, level):
            if time.perf_counter() >= deadline:
                return result("unknown", "time budget reached during expansion")
            if successor in discovered:
                continue
            if len(discovered) >= max_states:
                return result("unknown", "state budget reached; discovered states are not a closed proof")
            discovered.add(successor)
            predecessor[successor] = state
            pending.append(successor)
        expanded += 1
    return result("complete", "every legal successor of every discovered state was examined")
