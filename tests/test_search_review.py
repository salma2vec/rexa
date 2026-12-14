"""Independent tiny-state oracle for exact search and proof construction.

The oracle enumerates physical copies, scans resource breakpoints, and uses
repeated relaxation / set closure. It does not use Rexa feasibility, neighbor or
search helpers to establish expected answers. Every placement and one-bundle
transfer in each seeded instance is checked, including infeasible placements.
"""
from dataclasses import replace
from fractions import Fraction
from itertools import count, product
import random

import pytest

from rexa.model import Host, Instance, Pool, Workload, state_level, transition_level
from rexa.search import minimum_headroom, plan
from rexa.verify import verify


def physical_breakpoint(problem, state, transfer=None):
    """Find the first feasible resource breakpoint by scanning, not max-label search."""
    # A record is (logical bundle, physical host, migration-buffer-present).
    records = [(i, host, transfer is not None and i == transfer[0])
               for i, host in enumerate(state)]
    if transfer is not None:
        moving, target = transfer
        if tuple(sorted((state[moving], target))) not in problem.links:
            return None
        records.append((moving, target, True))
    for i, host, _ in records:
        if host not in problem.workloads[i].allowed_hosts:
            return None
    for left, (i, host, _) in enumerate(records):
        group = problem.workloads[i].anti_affinity
        if group is not None and any(j != i and other_host == host and
                                     problem.workloads[j].anti_affinity == group
                                     for j, other_host, _ in records[left + 1:]):
            return None

    constraints = []
    locations = [((h,), host.capacity, host.headroom) for h, host in enumerate(problem.hosts)]
    locations += [(pool.hosts, pool.capacity, pool.headroom) for pool in problem.pools]
    for hosts, capacity, expansion in locations:
        for r in range(len(problem.resources)):
            load = sum(problem.workloads[i].demand[r] +
                       (problem.workloads[i].copy_overhead[r] if copying else 0)
                       for i, host, copying in records if host in hosts)
            constraints.append((load, capacity[r], expansion[r]))
    breakpoints = {Fraction(0)}
    breakpoints.update(Fraction(load - capacity, expansion)
                       for load, capacity, expansion in constraints
                       if load > capacity and expansion > 0)
    for level in sorted(breakpoints):
        if all(load * level.denominator <= capacity * level.denominator +
               level.numerator * expansion for load, capacity, expansion in constraints):
            return level
    return None


def oracle_graph(problem):
    states = list(product(range(len(problem.hosts)), repeat=len(problem.workloads)))
    vertices = {state: physical_breakpoint(problem, state) for state in states}
    edges = []
    for state in states:
        for moving in range(len(problem.workloads)):
            for host in range(len(problem.hosts)):
                if host == state[moving]:
                    continue
                destination = state[:moving] + (host,) + state[moving + 1:]
                activation = physical_breakpoint(problem, state, (moving, host))
                assert transition_level(problem, state, destination) == activation
                assert transition_level(problem, destination, state) == activation
                if activation is not None:
                    assert vertices[state] is not None and vertices[destination] is not None
                    assert activation >= vertices[state] and activation >= vertices[destination]
                    edges.append((state, destination, activation, problem.workloads[moving].move_cost))
        assert state_level(problem, state) == vertices[state]
    return states, vertices, edges


def closure(edges, start, level=None, strict=False):
    reached = {start}
    while True:
        new = reached | {destination for source, destination, activation, _ in edges
                         if source in reached and (level is None or activation < level or
                                                   (not strict and activation == level))}
        if new == reached:
            return reached
        reached = new


def shortest_by_relaxation(edges, start, goal, level):
    # Bellman-Ford style fixed point with a snapshot each round, independently
    # of the implementation's priority queue and unfinished-workload heuristic.
    costs = {start: 0}
    while True:
        updated = dict(costs)
        for source, destination, activation, cost in edges:
            if activation <= level and source in costs:
                candidate = costs[source] + cost
                if destination not in updated or candidate < updated[destination]:
                    updated[destination] = candidate
        if updated == costs:
            return costs.get(goal)
        costs = updated


def threshold_by_scanning(edges, start, goal):
    levels = sorted({Fraction(0)} | {activation for _, _, activation, _ in edges})
    for level in levels:
        if goal in closure(edges, start, level):
            return level
    return None


def seeded_problem(seed):
    rng = random.Random(seed)
    n, m, dimensions = 2 + seed % 2, 2 + (seed // 2) % 2, 1 + (seed // 4) % 2
    for attempt in range(100):
        demands = [tuple(rng.randint(1, 4) for _ in range(dimensions)) for _ in range(n)]
        totals = tuple(sum(d[r] for d in demands) for r in range(dimensions))
        hosts = tuple(Host(f"h{h}", tuple(rng.randint(max(1, total // m), total + 1)
                                           for total in totals),
                           tuple(rng.choice((0, 0, 1, 2, 3)) for _ in range(dimensions)))
                      for h in range(m))
        works = []
        for i, demand in enumerate(demands):
            allowed = tuple(h for h in range(m) if rng.random() < 0.85)
            if not allowed:
                allowed = (rng.randrange(m),)
            works.append(Workload(f"w{i}", demand, tuple(rng.randint(0, 2) for _ in range(dimensions)),
                                  rng.randint(1, 9), allowed,
                                  "replicas" if seed % 5 == 0 and i < 2 else None))
        pools = []
        if seed % 3 != 0:
            pools.append(Pool("global", tuple(range(m)), totals,
                              tuple(rng.choice((0, 1, 2, 3)) for _ in range(dimensions))))
        if seed % 4 == 0:
            pools.append(Pool("partial", tuple(range(max(1, m - 1))),
                              tuple(max(1, total // 2) for total in totals),
                              tuple(rng.choice((0, 1, 2)) for _ in range(dimensions))))
        links = tuple((a, b) for a in range(m) for b in range(a + 1, m) if rng.random() < 0.8)
        problem = Instance(f"oracle-seed-{seed}-attempt-{attempt}",
                           tuple(f"r{r}" for r in range(dimensions)), hosts, tuple(works),
                           tuple(pools), links, (0,) * n, (0,) * n)
        baseline = [state for state in product(range(m), repeat=n)
                    if physical_breakpoint(problem, state) == 0]
        if len(baseline) >= 2:
            start = baseline[seed % len(baseline)]
            goal = baseline[(seed + len(baseline) // 2) % len(baseline)]
            return replace(problem, start=start, goal=goal)
    raise AssertionError(f"unable to construct feasible endpoints for deterministic seed {seed}")


@pytest.mark.parametrize("seed", range(24))
def test_exhaustive_tiny_graph_agrees_with_model_search_and_certificates(seed):
    problem = seeded_problem(seed)
    states, _, edges = oracle_graph(problem)
    expected_threshold = threshold_by_scanning(edges, problem.start, problem.goal)
    levels = {Fraction(0)}
    if expected_threshold is not None:
        levels.add(expected_threshold)
    for level in levels:
        expected_cost = shortest_by_relaxation(edges, problem.start, problem.goal, level)
        result = plan(problem, level=level, max_states=len(states))
        assert verify(problem, result.certificate).valid
        if expected_cost is None:
            assert result.status == "unreachable"
            assert {tuple(s) for s in result.certificate["states"]} == closure(edges, problem.start, level)
        else:
            assert result.status == "found" and result.cost == expected_cost

    minimum = minimum_headroom(problem, max_states=len(states))
    assert verify(problem, minimum.certificate).valid
    if expected_threshold is None:
        assert minimum.status == "unreachable"
        assert {tuple(s) for s in minimum.certificate["states"]} == closure(edges, problem.start)
    else:
        assert minimum.status == "found" and minimum.level == expected_threshold
        lower = {tuple(s) for s in minimum.certificate["lower_component"]}
        expected_lower = closure(edges, problem.start, expected_threshold, strict=True) if expected_threshold else set()
        assert lower == expected_lower

    # Resource limits may remove an answer, never justify a false negative or
    # an inflated minimum. Check every returned claim against the full graph.
    for budget in (1, 2, 3):
        limited = plan(problem, max_states=budget)
        if limited.status == "unknown":
            assert limited.certificate is None
        elif limited.status == "unreachable":
            assert problem.goal not in closure(edges, problem.start, Fraction(0))
            assert verify(problem, limited.certificate).valid
        else:
            assert limited.cost == shortest_by_relaxation(edges, problem.start, problem.goal, Fraction(0))
            assert verify(problem, limited.certificate).valid
        limited_minimum = minimum_headroom(problem, max_states=budget)
        if limited_minimum.status == "unknown":
            assert limited_minimum.certificate is None
        elif limited_minimum.status == "unreachable":
            assert expected_threshold is None
            assert verify(problem, limited_minimum.certificate).valid
        else:
            assert limited_minimum.level == expected_threshold
            assert verify(problem, limited_minimum.certificate).valid


@pytest.mark.parametrize("search", [plan, minimum_headroom])
def test_deadline_inside_expansion_never_emits_a_negative_certificate(search, monkeypatch):
    problem = Instance("clock-boundary", ("memory",),
                       (Host("a", (1,), (0,)), Host("b", (1,), (0,))),
                       (Workload("x", (1,), (0,), 1, (0, 1), None),),
                       (), ((0, 1),), (0,), (1,))
    ticks = count()
    with monkeypatch.context() as patch:
        patch.setattr("rexa.search.time.perf_counter", lambda: next(ticks) * 0.75)
        result = search(problem, timeout_seconds=1)
    assert result.status == "unknown" and result.certificate is None
