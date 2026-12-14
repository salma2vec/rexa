"""Bounded exact graph search; only complete closure justifies unreachability."""
from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
import heapq
import math
import time

from .model import (
    Instance, State, candidate_neighbors, legal_state, migration_cost,
    neighbors, parse_level, transition_level,
)


@dataclass
class SearchResult:
    status: str
    path: list[State]
    level: Fraction | None
    cost: int | None
    expanded: int
    certificate: dict | None
    reason: str
    elapsed_seconds: float

    def to_dict(self):
        return {
            "status": self.status, "path": [list(state) for state in self.path],
            "level": str(self.level) if self.level is not None else None,
            "cost": self.cost, "expanded": self.expanded,
            "certificate_kind": self.certificate["kind"] if self.certificate else None,
            "reason": self.reason, "elapsed_seconds": self.elapsed_seconds,
        }


def _budget(max_states, timeout_seconds):
    if type(max_states) is not int or max_states <= 0:
        raise ValueError("max_states must be a positive integer")
    if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float)):
        raise ValueError("timeout_seconds must be a positive finite number")
    if not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
        raise ValueError("timeout_seconds must be a positive finite number")
    start = time.perf_counter()
    return start, start + timeout_seconds


def _path(predecessor, goal):
    result = [goal]
    while result[-1] in predecessor:
        result.append(predecessor[result[-1]])
    result.reverse()
    return result


def _base(instance, kind):
    return {"schema_version": 1, "kind": kind, "instance_sha256": instance.fingerprint()}


def _path_cost(instance, path):
    return sum(migration_cost(instance, before, after) for before, after in zip(path, path[1:]))


def plan(instance: Instance, level=Fraction(0), max_states=100000, timeout_seconds=30) -> SearchResult:
    """A* with a consistent unfinished-bundle-cost heuristic and exact resources."""
    level = parse_level(level)
    if not legal_state(instance, instance.start, level) or not legal_state(instance, instance.goal, level):
        raise ValueError("start and goal must both be stable-feasible at the requested level")
    began, deadline = _budget(max_states, timeout_seconds)

    def heuristic(state):
        return sum(work.move_cost for i, work in enumerate(instance.workloads) if state[i] != instance.goal[i])

    frontier = [(heuristic(instance.start), 0, instance.start)]
    distance = {instance.start: 0}
    predecessor = {}
    expanded = 0

    def unknown(reason):
        return SearchResult("unknown", [], level, None, expanded, None, reason, time.perf_counter() - began)

    while frontier:
        if time.perf_counter() >= deadline:
            return unknown("time budget reached; no unreachability certificate")
        _, cost, state = heapq.heappop(frontier)
        if distance[state] != cost:
            continue
        if state == instance.goal:
            path = _path(predecessor, state)
            certificate = {**_base(instance, "path"), "level": str(level),
                           "path": [list(s) for s in path], "cost": cost}
            return SearchResult("found", path, level, cost, expanded, certificate,
                                "A* found a minimum-cost route; certificate checks feasibility, not cost optimality",
                                time.perf_counter() - began)
        expanded += 1
        for destination, edge_cost in neighbors(instance, state, level):
            if time.perf_counter() >= deadline:
                return unknown("time budget reached during expansion; closure is incomplete")
            candidate = cost + edge_cost
            if candidate >= distance.get(destination, math.inf):
                continue
            if destination not in distance and len(distance) >= max_states:
                return unknown("state budget reached; discovered frontier is not a closed proof")
            distance[destination] = candidate
            predecessor[destination] = state
            heapq.heappush(frontier, (candidate + heuristic(destination), candidate, destination))
    certificate = {**_base(instance, "closed_component"), "level": str(level),
                   "states": [list(s) for s in sorted(distance)]}
    return SearchResult("unreachable", [], level, None, expanded, certificate,
                        "complete reachable component excludes the goal", time.perf_counter() - began)


def minimum_headroom(instance: Instance, max_states=100000, timeout_seconds=30) -> SearchResult:
    """Bottleneck Dijkstra plus a strict-sublevel cut proves the rational threshold."""
    if not legal_state(instance, instance.start, 0) or not legal_state(instance, instance.goal, 0):
        raise ValueError("headroom queries require both fixed endpoints to be stable-feasible at level 0")
    began, deadline = _budget(max_states, timeout_seconds)
    distance = {instance.start: Fraction(0)}
    predecessor = {}
    frontier = [(Fraction(0), instance.start)]
    expanded = 0

    def unknown(reason):
        return SearchResult("unknown", [], None, None, expanded, None, reason, time.perf_counter() - began)

    while frontier:
        if time.perf_counter() >= deadline:
            return unknown("time budget reached; minimum headroom is unresolved")
        current, state = heapq.heappop(frontier)
        if distance[state] != current:
            continue
        if state == instance.goal:
            path = _path(predecessor, state)
            cost = _path_cost(instance, path)
            lower = sorted(s for s, value in distance.items() if value < current)
            certificate = {**_base(instance, "minimum_headroom"), "level": str(current),
                           "path": [list(s) for s in path], "cost": cost,
                           "lower_component": [list(s) for s in lower]}
            return SearchResult("found", path, current, cost, expanded, certificate,
                                "minimum headroom; returned route cost is feasible but not optimized",
                                time.perf_counter() - began)
        expanded += 1
        for destination in candidate_neighbors(instance, state):
            if time.perf_counter() >= deadline:
                return unknown("time budget reached during expansion; strict-sublevel proof is incomplete")
            required = transition_level(instance, state, destination)
            if required is None:
                continue
            candidate = max(current, required)
            if destination in distance and candidate >= distance[destination]:
                continue
            if destination not in distance and len(distance) >= max_states:
                return unknown("state budget reached; minimum headroom is unresolved")
            distance[destination] = candidate
            predecessor[destination] = state
            heapq.heappush(frontier, (candidate, destination))
    certificate = {**_base(instance, "headroom_unreachable"),
                   "states": [list(s) for s in sorted(distance)]}
    return SearchResult("unreachable", [], None, None, expanded, certificate,
                        "a closed finite-activation component excludes the goal for this headroom family",
                        time.perf_counter() - began)
