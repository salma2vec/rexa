"""Exact H0 of the declared capacity filtration, with explicit enumeration limits.

Vertices are placements, not hosts. An undirected edge is one reversible serial
migration. This module analyzes the finite graph allowed by an Instance; it does
not construct higher-dimensional cells or issue independent certificates.
"""
from __future__ import annotations

from fractions import Fraction
from itertools import product
import math
import time

from .model import Instance, State, candidate_neighbors, state_level, transition_level


def _limits(max_states: int, max_edges: int, timeout_seconds: float) -> float:
    for name, value in (("max_states", max_states), ("max_edges", max_edges)):
        if type(value) is not int or value < 0:
            raise ValueError(f"{name} must be a nonnegative integer")
    if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float)):
        raise ValueError("timeout_seconds must be a finite nonnegative number")
    try:
        timeout = float(timeout_seconds)
    except OverflowError as error:
        raise ValueError("timeout_seconds must be a finite nonnegative number") from error
    if not math.isfinite(timeout) or timeout < 0:
        raise ValueError("timeout_seconds must be a finite nonnegative number")
    return timeout


def _filtration(vertices, edges, start_id, goal_id):
    """Process each level atomically: all vertex births, then all edge unions.

    The elder rule retains the earlier birth, breaking equal-birth ties by ID.
    Empty intervals are omitted from the barcode and retained as merge events.
    """
    vertex_events: dict[Fraction, list[int]] = {}
    edge_events: dict[Fraction, list[tuple[int, int]]] = {}
    births = {}
    for index, _, birth in vertices:
        vertex_events.setdefault(birth, []).append(index)
        births[index] = birth
    for source, target, level in edges:
        edge_events.setdefault(level, []).append((source, target))
    levels = sorted({Fraction(0)} | vertex_events.keys() | edge_events.keys())
    parent = {}
    deaths = {}
    merges = []
    curve = []
    components = 0
    active_edges = 0
    first_connection = None

    def find(index):
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    for level in levels:
        for index in vertex_events.get(level, ()):
            parent[index] = index
            components += 1
        for source, target in edge_events.get(level, ()):
            active_edges += 1
            a, b = find(source), find(target)
            if a == b:
                continue
            survivor, removed = sorted((a, b), key=lambda index: (births[index], index))
            parent[removed] = survivor
            deaths[removed] = level
            components -= 1
            merges.append({
                "level": str(level), "surviving_component": survivor,
                "merged_component": removed, "birth": str(births[removed]),
                "zero_length": births[removed] == level,
            })
        connected = (start_id in parent and goal_id in parent
                     and find(start_id) == find(goal_id))
        if connected and first_connection is None:
            first_connection = level
        curve.append({
            "level": str(level), "vertices": len(parent), "edges": active_edges,
            "components": components, "start_goal_connected": connected,
        })

    bars = []
    for index, _, birth in vertices:
        death = deaths.get(index)
        if death == birth:
            continue
        bars.append({"id": index, "representative": index, "birth": str(birth),
                     "death": str(death) if death is not None else None})
    bars.sort(key=lambda bar: (Fraction(bar["birth"]), bar["id"]))
    return levels, curve, bars, merges, first_connection


def analyze(instance: Instance, max_states: int = 2000, max_edges: int = 100000,
            timeout_seconds: float = 30) -> dict:
    """Enumerate and analyze the graph's exact rational capacity activation events.

    ``max_states`` counts candidate placements examined, including placements
    rejected by rigid constraints. ``max_edges`` counts undirected candidate
    pairs whose activation is evaluated, including rigidly rejected transfers.
    The wall-clock budget is checked between enumeration operations. The bounded
    retained graph is then reduced to H0; this is not a hard real-time deadline.

    On ``unknown``, all curves/bars describe only the enumerated subgraph.
    ``observed_connection_level`` is a witnessed upper bound if present;
    ``critical_level`` is populated only after exhaustive enumeration. An absent
    connection in an incomplete graph is never a proof of unreachability.
    """
    timeout = _limits(max_states, max_edges, timeout_seconds)
    began = time.monotonic()
    deadline = began + timeout
    vertices: list[tuple[int, State, Fraction]] = []
    edges: list[tuple[int, int, Fraction]] = []
    state_to_id: dict[State, int] = {}
    examined = rejected = checked_pairs = rejected_pairs = probes = 0
    limit_hits = []
    state_complete = True
    edge_complete = True

    # The full product is never materialized. Its size is descriptive, not used
    # as a substitute for examining placements or establishing graph closure.
    candidate_total = math.prod(len(work.allowed_hosts) for work in instance.workloads)
    for state in product(*(sorted(work.allowed_hosts) for work in instance.workloads)):
        if time.monotonic() >= deadline:
            state_complete = False
            limit_hits.append("timeout")
            break
        if examined >= max_states:
            state_complete = False
            limit_hits.append("max_states")
            break
        examined += 1
        birth = state_level(instance, state)
        if birth is None:
            rejected += 1
            continue
        index = len(vertices)
        state_to_id[state] = index
        vertices.append((index, state, birth))

    for source_id, source, source_birth in vertices:
        if not edge_complete:
            break
        if time.monotonic() >= deadline:
            edge_complete = False
            if "timeout" not in limit_hits:
                limit_hits.append("timeout")
            break
        for target in candidate_neighbors(instance, source):
            if time.monotonic() >= deadline:
                edge_complete = False
                if "timeout" not in limit_hits:
                    limit_hits.append("timeout")
                break
            probes += 1
            target_id = state_to_id.get(target)
            # Missing vertices cannot contribute an edge to the retained graph.
            # Incomplete placement enumeration already prevents a global claim.
            if target_id is None or source_id >= target_id:
                continue
            if checked_pairs >= max_edges:
                edge_complete = False
                limit_hits.append("max_edges")
                break
            checked_pairs += 1
            activation = transition_level(instance, source, target)
            if activation is None:
                rejected_pairs += 1
                continue
            target_birth = vertices[target_id][2]
            # Taking the maximum also makes the filtration contract explicit:
            # an edge can never precede either endpoint.
            activation = max(activation, source_birth, target_birth)
            edges.append((source_id, target_id, activation))

    complete = state_complete and edge_complete
    start_id = state_to_id.get(instance.start)
    goal_id = state_to_id.get(instance.goal)
    levels, curve, bars, merges, observed = _filtration(vertices, edges, start_id, goal_id)
    critical = observed if complete else None
    if complete:
        connection_status = "connected" if observed is not None else "never_connected"
        reason = "All allowed placements and their finite candidate transitions were examined."
    else:
        connection_status = "observed_upper_bound" if observed is not None else "unresolved"
        reason = "Enumeration stopped at " + ", ".join(limit_hits) + "; global topology is unresolved."
    return {
        "schema_version": 1,
        "kind": "capacity_filtration_h0",
        "instance_sha256": instance.fingerprint(),
        "status": "complete" if complete else "unknown",
        "reason": reason,
        "states": [{"id": index, "state": list(state), "birth": str(birth)}
                   for index, state, birth in vertices],
        "edges": [{"source": source, "target": target, "level": str(level)}
                  for source, target, level in edges],
        "levels": [str(level) for level in levels],
        "curve": curve,
        "bars": bars,
        "merges": merges,
        "critical_level": str(critical) if critical is not None else None,
        "observed_connection_level": str(observed) if observed is not None else None,
        "connection_status": connection_status,
        "endpoints": {"start": list(instance.start), "goal": list(instance.goal),
                      "start_id": start_id, "goal_id": goal_id},
        "counts": {
            "candidate_states_total": candidate_total,
            "candidate_states_examined": examined,
            "states": len(vertices), "rigidly_excluded_states": rejected,
            "neighbor_probes": probes, "candidate_edges_examined": checked_pairs,
            "edges": len(edges), "rigidly_excluded_edges": rejected_pairs,
            "levels": len(levels), "bars": len(bars), "merges": len(merges),
            "zero_length_merges": sum(event["zero_length"] for event in merges),
            "final_components": curve[-1]["components"],
            "state_enumeration_complete": state_complete,
            "retained_vertex_edge_enumeration_complete": edge_complete,
        },
        "limits": {"max_states": max_states, "max_edges": max_edges,
                   "timeout_seconds": timeout, "hit": limit_hits},
        "scope": {
            "topology": "H0 of an undirected placement graph; no higher-dimensional cells.",
            "graph": "entire_declared_graph" if complete else "enumerated_subgraph_only",
            "capacity_family": "capacity + level * declared headroom, with rigid zero coefficients",
            "migration": "one serial reversible migration with both copies reserved at peak",
            "barcode": "half-open [birth, death); zero-length pairs appear only in merges",
            "open_bars": ("survive all finite events in the declared graph" if complete else
                          "survive observed events only; missing vertices/edges may change them"),
            "connection": ("exact threshold or absence within the declared headroom family" if complete else
                           "an observed connection is an upper bound; absence proves nothing globally"),
            "physical_safety": "No physical-system safety or higher-homology claim.",
            "independent_certificate": False,
        },
        "elapsed_seconds": time.monotonic() - began,
    }
