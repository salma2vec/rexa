"""Small exact oracles, truncation counterexamples and standalone-viewer checks."""
from dataclasses import replace
from fractions import Fraction
from itertools import product
import json
import random
import re
import shutil
import subprocess

import pytest

from rexa.model import Host, Instance, Pool, Workload
from rexa.topology import analyze
from rexa.viewer import write_viewer


def swap(headroom=0, affinity=None):
    return Instance(
        "fragmented swap", ("memory",),
        (Host("left", (1,), (headroom,)), Host("right", (1,), (headroom,))),
        tuple(Workload(name, (1,), (0,), 1, (0, 1), affinity) for name in ("a", "b")),
        (), ((0, 1),), (0, 1), (1, 0),
    )


def payload_from_html(path):
    html = path.read_text(encoding="utf-8")
    match = re.search(r'<script id="rexa-data" type="application/json">(.*?)</script>', html, re.S)
    assert match is not None
    return html, json.loads(match.group(1))


def test_rigid_swap_has_two_components_at_every_finite_level():
    result = analyze(swap())
    assert result["status"] == "complete"
    assert result["critical_level"] is None
    assert result["connection_status"] == "never_connected"
    assert result["levels"] == ["0"]
    assert result["curve"] == [{"level": "0", "vertices": 2, "edges": 0,
                                "components": 2, "start_goal_connected": False}]
    assert result["counts"]["rigidly_excluded_states"] == 2
    assert len(result["bars"]) == 2
    assert all(bar["death"] is None for bar in result["bars"])


def test_fractional_critical_level_and_simultaneous_births():
    result = analyze(swap(headroom=2), max_states=4, max_edges=4)
    assert result["status"] == "complete"
    assert result["critical_level"] == "1/2"
    assert result["observed_connection_level"] == "1/2"
    assert result["levels"] == ["0", "1/2"]
    assert [p["components"] for p in result["curve"]] == [2, 1]
    assert result["curve"][-1] == {"level": "1/2", "vertices": 4, "edges": 4,
                                   "components": 1, "start_goal_connected": True}
    assert result["counts"]["zero_length_merges"] == 2
    assert sorted((bar["birth"], bar["death"] or "infinity")
                  for bar in result["bars"]) == [("0", "1/2"), ("0", "infinity")]
    pairs = {(edge["source"], edge["target"]) for edge in result["edges"]}
    assert len(pairs) == 4
    assert all(a < b for a, b in pairs)
    assert json.loads(json.dumps(result))["critical_level"] == "1/2"


def test_vertex_births_can_increase_component_count():
    instance = Instance(
        "new isolated placement", ("memory",),
        (Host("current", (1,), (0,)), Host("future", (0,), (1,))),
        (Workload("a", (1,), (0,), 1, (0, 1), None),), (), (), (0,), (1,),
    )
    result = analyze(instance)
    assert result["status"] == "complete"
    assert result["levels"] == ["0", "1"]
    assert [p["vertices"] for p in result["curve"]] == [1, 2]
    assert [p["components"] for p in result["curve"]] == [1, 2]
    assert result["critical_level"] is None


def test_identical_endpoints_connect_only_when_the_vertex_exists():
    instance = Instance(
        "late endpoint", ("memory",), (Host("a", (0,), (3,)),),
        (Workload("w", (2,), (0,), 1, (0,), None),), (), (), (0,), (0,),
    )
    result = analyze(instance, max_states=1, max_edges=0)
    assert result["status"] == "complete"
    assert result["critical_level"] == "2/3"
    assert [p["start_goal_connected"] for p in result["curve"]] == [False, True]


def test_pool_and_copy_overhead_control_transfer_activation():
    instance = Instance(
        "copy peak and shared pool", ("cpu", "memory"),
        (Host("a", (2, 1), (2, 2)), Host("b", (2, 1), (2, 2))),
        (Workload("w", (2, 1), (1, 2), 3, (0, 1), None),),
        (Pool("shared", (0, 1), (4, 2), (1, 4)),), ((0, 1),), (0,), (1,),
    )
    result = analyze(instance)
    assert [row["birth"] for row in result["states"]] == ["0", "0"]
    assert result["edges"] == [{"source": 0, "target": 1, "level": "2"}]
    assert result["critical_level"] == "2"


def test_headroom_cannot_remove_rigid_affinity():
    instance = swap(headroom=100, affinity="replicas")
    result = analyze(instance)
    assert result["status"] == "complete"
    assert result["counts"]["states"] == 2
    assert result["edges"] == []
    assert result["connection_status"] == "never_connected"


def test_state_limit_counts_rejected_candidates_and_never_claims_unreachable():
    result = analyze(swap(), max_states=2)
    assert result["status"] == "unknown"
    assert result["counts"]["candidate_states_examined"] == 2
    assert result["counts"]["states"] == 1
    assert result["connection_status"] == "unresolved"
    assert result["critical_level"] is None
    assert result["scope"]["graph"] == "enumerated_subgraph_only"


@pytest.mark.parametrize("limits", [{"max_states": 3}, {"max_edges": 3}])
def test_truncated_but_connected_graph_only_reports_an_upper_bound(limits):
    result = analyze(swap(headroom=2), **limits)
    assert result["status"] == "unknown"
    assert result["critical_level"] is None
    assert result["observed_connection_level"] == "1/2"
    assert result["connection_status"] == "observed_upper_bound"
    assert result["curve"][-1]["start_goal_connected"] is True


@pytest.mark.parametrize("limits", [{"timeout_seconds": 0}, {"max_states": 0}])
def test_empty_budget_is_unknown_and_serializable(limits):
    result = analyze(swap(headroom=2), **limits)
    assert result["status"] == "unknown"
    assert result["states"] == []
    assert result["critical_level"] is None
    assert result["observed_connection_level"] is None
    assert result["curve"][0]["components"] == 0
    json.dumps(result, allow_nan=False)


@pytest.mark.parametrize("limits", [
    {"max_states": True}, {"max_states": -1}, {"max_edges": 1.5},
    {"max_edges": False}, {"timeout_seconds": -1},
    {"timeout_seconds": float("nan")}, {"timeout_seconds": float("inf")},
    {"timeout_seconds": True}, {"timeout_seconds": 10**1000},
])
def test_invalid_limits_fail_before_enumeration(limits):
    with pytest.raises(ValueError):
        analyze(swap(), **limits)


def oracle(instance):
    """Independent tiny graph: explicit allocations + DFS, no model helpers."""
    def loads(state):
        rows = [[0] * len(instance.resources) for _ in instance.hosts]
        for w, host in enumerate(state):
            for r, value in enumerate(instance.workloads[w].demand):
                rows[host][r] += value
        return rows

    def activation(rows):
        constraints = [(rows[h], host.capacity, host.headroom)
                       for h, host in enumerate(instance.hosts)]
        for pool in instance.pools:
            value = [sum(rows[h][r] for h in pool.hosts) for r in range(len(instance.resources))]
            constraints.append((value, pool.capacity, pool.headroom))
        required = Fraction(0)
        for demand, capacity, headroom in constraints:
            for value, bound, credit in zip(demand, capacity, headroom):
                if value > bound:
                    if credit == 0:
                        return None
                    required = max(required, Fraction(value - bound, credit))
        return required

    vertices = {}
    for state in product(*(work.allowed_hosts for work in instance.workloads)):
        birth = activation(loads(state))
        if birth is not None:
            vertices[state] = birth
    edges = []
    ordered = sorted(vertices)
    for i, source in enumerate(ordered):
        for target in ordered[i + 1:]:
            changed = [w for w in range(len(source)) if source[w] != target[w]]
            if len(changed) != 1:
                continue
            w = changed[0]
            if tuple(sorted((source[w], target[w]))) not in instance.links:
                continue
            peak = loads(source)
            for r, value in enumerate(instance.workloads[w].demand):
                overhead = instance.workloads[w].copy_overhead[r]
                peak[source[w]][r] += overhead
                peak[target[w]][r] += value + overhead
            level = activation(peak)
            if level is not None:
                edges.append((source, target, level))
    levels = sorted({Fraction(0)} | set(vertices.values()) | {e[2] for e in edges})
    curve = []
    for level in levels:
        graph = {state: set() for state, birth in vertices.items() if birth <= level}
        active_edges = [e for e in edges if e[2] <= level]
        for a, b, _ in active_edges:
            graph[a].add(b)
            graph[b].add(a)
        unseen = set(graph)
        components = []
        while unseen:
            todo = [unseen.pop()]
            component = set(todo)
            while todo:
                state = todo.pop()
                for other in graph[state] & unseen:
                    unseen.remove(other)
                    component.add(other)
                    todo.append(other)
            components.append(component)
        curve.append({"level": str(level), "vertices": len(graph), "edges": len(active_edges),
                      "components": len(components), "start_goal_connected": any(
                          instance.start in c and instance.goal in c for c in components)})
    return curve


@pytest.mark.parametrize("seed", range(12))
def test_entire_curve_matches_independent_tiny_graph_oracle(seed):
    rng = random.Random(seed)
    instance = Instance(
        f"tiny oracle {seed}", ("cpu", "memory"),
        tuple(Host(f"h{h}", tuple(rng.randrange(5) for _ in range(2)),
                   tuple(rng.randrange(3) for _ in range(2))) for h in range(2)),
        tuple(Workload(f"w{w}", tuple(rng.randrange(1, 3) for _ in range(2)),
                       tuple(rng.randrange(2) for _ in range(2)), 1, (0, 1), None)
              for w in range(3)),
        (Pool("shared", (0, 1), (6, 6), (1, 2)),), ((0, 1),), (0, 1, 0), (1, 0, 1),
    )
    result = analyze(instance)
    expected = oracle(instance)
    assert result["status"] == "complete"
    assert result["curve"] == expected
    connected_levels = [row["level"] for row in expected if row["start_goal_connected"]]
    assert result["critical_level"] == (connected_levels[0] if connected_levels else None)
    for row in expected:
        level = Fraction(row["level"])
        live_bars = sum(Fraction(bar["birth"]) <= level and
                        (bar["death"] is None or level < Fraction(bar["death"]))
                        for bar in result["bars"])
        assert live_bars == row["components"]


def test_viewer_contains_exact_path_phases_and_pool_data(tmp_path):
    instance = Instance(
        "copy buffer", ("memory",),
        (Host("a", (1,), (1,)), Host("b", (1,), (1,))),
        (Workload("w", (1,), (1,), 2, (0, 1), None),),
        (Pool("shared", (0, 1), (2,), (2,)),), ((0, 1),), (0,), (1,),
    )
    output = write_viewer(instance, analyze(instance), tmp_path / "nested" / "viewer.html",
                          path=[(0,), (1,)], verification={"valid": True, "kind": "path"})
    html, data = payload_from_html(output)
    step = data["path"]["steps"][0]
    assert step["before"] == [["1"], ["0"]]
    assert step["overlap"] == [["2"], ["2"]]
    assert step["after"] == [["0"], ["1"]]
    assert step["level"] == "1"
    assert data["instance"]["pools"][0]["hosts"] == ["a", "b"]
    assert data["verification"]["valid"] is True
    assert 'data-phase="overlap"' in html
    assert '<input id="level" type="range"' in html
    assert not re.search(r'<(?:script|link)\b[^>]*(?:src|href)\s*=', html)


def test_viewer_escapes_hostile_labels_and_script_terminators(tmp_path):
    hostile = '</script><script id="pwn">alert(1)</script><img src=x onerror=alert(2)>\u2028&'
    instance = replace(swap(headroom=2), name=hostile,
                       hosts=(Host(hostile, (1,), (2,)), Host("safe", (1,), (2,))))
    result = analyze(instance)
    result["untrusted_note"] = hostile
    output = write_viewer(instance, result, tmp_path / "escape.html",
                          verification={"valid": False, "message": hostile})
    html, data = payload_from_html(output)
    assert data["instance"]["name"] == hostile
    assert data["instance"]["hosts"][0]["id"] == hostile
    assert data["verification"]["message"] == hostile
    assert hostile not in html
    assert '<script id="pwn">' not in html
    assert html.count("</script>") == 2
    assert "\\u003c/script\\u003e" in html
    assert "\\u2028" in html
    assert ".innerHTML" not in html


def test_viewer_rejects_mismatched_instance_and_malformed_path(tmp_path):
    instance = swap()
    with pytest.raises(ValueError, match="fingerprint"):
        write_viewer(instance, analyze(swap(headroom=2)), tmp_path / "bad.html")
    with pytest.raises(ValueError):
        write_viewer(instance, analyze(instance), tmp_path / "bad.html", path=[(False, 1)])
    assert not (tmp_path / "bad.html").exists()


@pytest.mark.skipif(shutil.which("node") is None, reason="Node is optional for JavaScript syntax checking")
def test_embedded_viewer_javascript_parses(tmp_path):
    instance = swap(headroom=2)
    html = write_viewer(instance, analyze(instance), tmp_path / "viewer.html").read_text()
    script = re.search(r'<script>\s*(.*?)</script>', html, re.S).group(1)
    result = subprocess.run([shutil.which("node"), "--check"], input=script, text=True,
                            capture_output=True, timeout=10, check=False)
    assert result.returncode == 0, result.stderr
