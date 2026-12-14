"""Retained synthetic controls; every requested seed and solver status is written."""
from __future__ import annotations

from collections import Counter
import csv
from datetime import datetime, timezone
from fractions import Fraction
import hashlib
from importlib import metadata
import json
import math
from pathlib import Path
import platform
import random
import time

from .model import Host, Instance, Pool, Workload, load_instance, transition_level
from .search import minimum_headroom, plan
from .verify import verify


def _dump(value, path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, sort_keys=True, allow_nan=False) + "\n")


def seeded_instance(seed: int) -> Instance:
    """Small heterogeneous placements; capacities make both endpoints valid.

    These are conditioned synthetic examples, not production workload samples.
    Each seed is retained, regardless of reachability or optimizer outcome.
    """
    rng = random.Random(seed)
    m, n, dimensions = 3, rng.randrange(3, 6), 2
    start = tuple(rng.randrange(m) for _ in range(n))
    goal = tuple(rng.randrange(m) for _ in range(n))
    demands = [tuple(rng.randrange(1, 6) for _ in range(dimensions)) for _ in range(n)]
    allowed = []
    for i in range(n):
        hosts = {start[i], goal[i]}
        hosts.update(h for h in range(m) if rng.random() < 0.7)
        allowed.append(tuple(sorted(hosts)))
    capacities = [tuple(max(sum(demands[i][r] for i in range(n) if start[i] == h),
                            sum(demands[i][r] for i in range(n) if goal[i] == h))
                        + rng.randrange(0, 3) for r in range(dimensions)) for h in range(m)]
    hosts = tuple(Host(f"h{h}", capacities[h], tuple(rng.randrange(0, 3) for _ in range(dimensions)))
                  for h in range(m))
    workloads = tuple(Workload(f"w{i}", demands[i], tuple(rng.randrange(0, 3) for _ in range(dimensions)),
                               rng.randrange(1, 6), allowed[i], None) for i in range(n))
    total = tuple(sum(d[r] for d in demands) for r in range(dimensions))
    pools = (Pool("shared", tuple(range(m)), tuple(t + rng.randrange(0, 5) for t in total),
                  tuple(rng.randrange(1, 4) for _ in range(dimensions))),)
    links = ((0, 1), (1, 2)) if seed % 3 == 0 else ((0, 1), (0, 2), (1, 2))
    return Instance(f"seed-{seed:03d}", ("cpu", "memory"), hosts, workloads, pools, links, start, goal)


def budget_control() -> Instance:
    """A feasible complete graph that deliberately exceeds the stored-state limit."""
    return Instance("budget-limit", ("memory",),
                    tuple(Host(f"h{h}", (100,), (1,)) for h in range(3)),
                    tuple(Workload(f"w{i}", (1,), (0,), 1, (0, 1, 2), None) for i in range(7)),
                    (), ((0, 1), (0, 2), (1, 2)), (0,) * 7, (2,) * 7)


def direct_greedy(instance: Instance, level=Fraction(0)):
    """Only move a misplaced bundle directly to its goal, in index order.

    A blocked result is a heuristic failure, never an unreachability proof.
    """
    began = time.perf_counter()
    path, cost = [instance.start], 0
    while path[-1] != instance.goal:
        current = path[-1]
        for i, (source, destination) in enumerate(zip(current, instance.goal)):
            if source == destination:
                continue
            candidate = tuple(destination if j == i else h for j, h in enumerate(current))
            activation = transition_level(instance, current, candidate)
            if activation is not None and activation <= level:
                path.append(candidate)
                cost += instance.workloads[i].move_cost
                break
        else:
            return {"status": "blocked", "cost": None, "path": [list(s) for s in path],
                    "elapsed_seconds": time.perf_counter() - began,
                    "scope": "No legal direct-to-goal move; detours were not searched"}
    return {"status": "found", "cost": cost, "path": [list(s) for s in path],
            "elapsed_seconds": time.perf_counter() - began}


def _checked_result(instance, result, directory, label, max_states):
    check_started = time.perf_counter()
    checked = verify(instance, result.certificate, max_states=max(200000, 2 * max_states + 1)) \
        if result.certificate is not None else None
    check_seconds = time.perf_counter() - check_started if checked is not None else None
    if checked is not None and not checked.valid:
        raise RuntimeError(f"{instance.name}/{label}: generated certificate rejected: {checked.message}")
    if result.status == "unknown" and result.certificate is not None:
        raise RuntimeError("unknown search output must not contain a proof")
    artifact = {"schema_version": 1, "instance": instance.to_dict(),
                "certificate": result.certificate,
                "result": {**result.to_dict(), "verification": checked.to_dict() if checked else None}}
    _dump(artifact, directory / (label + ".json"))
    certificate_bytes = len(json.dumps(result.certificate, sort_keys=True, separators=(",", ":")).encode()) \
        if result.certificate is not None else 0
    return {**result.to_dict(), "verification": checked.to_dict() if checked else None,
            "verification_seconds": check_seconds, "certificate_bytes": certificate_bytes,
            "artifact": label + ".json"}


def run_case(instance, directory, *, seed=None, max_states=5000, timeout_seconds=10):
    from .milp import endpoint, optimize_reachable

    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    _dump(instance.to_dict(), directory / "instance.json")
    fixed = plan(instance, max_states=max_states, timeout_seconds=timeout_seconds)
    threshold = minimum_headroom(instance, max_states=max_states, timeout_seconds=timeout_seconds)
    began = time.perf_counter()
    static = endpoint(instance, time_limit=timeout_seconds)
    static_seconds = time.perf_counter() - began
    static_path = None
    if static.state is not None:
        target = instance.with_goal(static.state)
        route = plan(target, max_states=max_states, timeout_seconds=timeout_seconds)
        static_path = _checked_result(target, route, directory, "static-endpoint-route", max_states)
    integrated = optimize_reachable(instance, max_rounds=12, max_states=max_states,
                                    timeout_seconds=timeout_seconds)
    _dump(integrated, directory / "optimized.json")
    # Recheck artifacts at the benchmark boundary too; result metadata is not authority.
    for artifact in [*integrated["cut_artifacts"], *([integrated["path_artifact"]] if integrated["path_artifact"] else [])]:
        model = Instance.from_dict(artifact["instance"])
        check = verify(model, artifact["certificate"], max_states=max(200000, 2 * max_states + 1))
        if not check.valid:
            raise RuntimeError(f"optimizer artifact rejected: {check.message}")
    row = {
        "name": instance.name, "seed": seed, "instance_sha256": instance.fingerprint(),
        "hosts": len(instance.hosts), "workloads": len(instance.workloads), "resources": len(instance.resources),
        "placement_upper_bound": math.prod(len(w.allowed_hosts) for w in instance.workloads),
        "budget": {"max_states": max_states, "timeout_seconds_per_method": timeout_seconds},
        "greedy": direct_greedy(instance),
        "fixed": _checked_result(instance, fixed, directory, "fixed", max_states),
        "headroom": _checked_result(instance, threshold, directory, "headroom", max_states),
        "static_endpoint": {**static.to_dict(), "elapsed_seconds": static_seconds, "route": static_path},
        "optimized": {
            "status": integrated["status"], "reason": integrated["reason"], "rounds": integrated["rounds"],
            "cuts": len(integrated["cut_artifacts"]), "expanded": integrated["expanded"],
            "active_hosts": integrated["endpoint"]["active_hosts"] if integrated["endpoint"] else None,
            "route_cost": integrated["path_artifact"]["certificate"]["cost"] if integrated["path_artifact"] else None,
            "elapsed_seconds": integrated["elapsed_seconds"], "artifact": "optimized.json",
        },
    }
    _dump(row, directory / "summary.json")
    return row


def _versions():
    values = {"python": platform.python_version(), "platform": platform.platform(), "machine": platform.machine()}
    for name in ("numpy", "scipy"):
        try:
            values[name] = metadata.version(name)
        except metadata.PackageNotFoundError:
            values[name] = None
    values["source_sha256"] = {
        p.name: hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(Path(__file__).parent.glob("*.py"))
    }
    return values


def run_suite(examples_path, output_path, seeds=12, max_states=5000, timeout_seconds=10):
    """Run every fixture + consecutive random seed + an explicit unknown control.

    Refuse a nonempty output directory so earlier results cannot be overwritten.
    Every completed case is saved before the next case starts.
    """
    if type(seeds) is not int or seeds < 0 or seeds > 10000:
        raise ValueError("seeds must be an integer between 0 and 10000")
    if type(max_states) is not int or max_states <= 0:
        raise ValueError("max_states must be a positive integer")
    if type(timeout_seconds) not in (int, float) or not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
        raise ValueError("timeout_seconds must be a positive finite number")
    examples, output = Path(examples_path), Path(output_path)
    fixtures = sorted(examples.glob("*.json"))
    if not fixtures:
        raise ValueError("examples_path contains no JSON fixtures")
    if output.exists() and (not output.is_dir() or any(output.iterdir())):
        raise ValueError("output directory must be new or empty; preserve earlier runs")
    # Parse everything before creating outputs, so malformed fixture input fails cleanly.
    cases = [(load_instance(path), None, max_states) for path in fixtures]
    cases += [(seeded_instance(seed), seed, max_states) for seed in range(seeds)]
    cases.append((budget_control(), None, min(max_states, 8)))
    names = [i.name for i, _, _ in cases]
    if len(set(names)) != len(names):
        raise ValueError("case names must be unique")
    # Directory names come from generated ordinal indices, never untrusted instance names.
    output.mkdir(parents=True, exist_ok=True)
    began = time.perf_counter()
    protocol = {
        "schema_version": 1, "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "environment": _versions(), "seeds": list(range(seeds)), "named_fixtures": len(fixtures),
        "max_states": max_states, "timeout_seconds_per_method": timeout_seconds,
        "case_names": names, "budget_control_max_states": min(max_states, 8),
        "scope": "Small synthetic fixtures + endpoint-conditioned random placements; no production trace or scalability estimate",
        "methods": "Direct-goal greedy; A* at zero headroom; bottleneck search; static HiGHS endpoint + route; checked-cut HiGHS loop",
        "authority": "Path/closure/headroom certificates are independently checked; MILP optimality reports are numerical",
    }
    _dump(protocol, output / "protocol.json")
    rows = []
    for index, (instance, seed, limit) in enumerate(cases):
        relative = f"case-{index:03d}"
        row = run_case(instance, output / relative, seed=seed, max_states=limit, timeout_seconds=timeout_seconds)
        row["directory"] = relative
        rows.append(row)
        _dump({"completed": len(rows), "requested": len(cases), "rows": rows}, output / "progress.json")
    summary = {
        "schema_version": 1, "protocol": protocol, "cases": len(rows), "rows": rows,
        "fixed_statuses": dict(Counter(r["fixed"]["status"] for r in rows)),
        "headroom_statuses": dict(Counter(r["headroom"]["status"] for r in rows)),
        "optimized_statuses": dict(Counter(r["optimized"]["status"] for r in rows)),
        "greedy_blocked_but_path_found": sum(r["greedy"]["status"] == "blocked" and r["fixed"]["status"] == "found" for r in rows),
        "static_endpoint_unreachable": sum(r["static_endpoint"]["route"] is not None and
                                           r["static_endpoint"]["route"]["status"] == "unreachable" for r in rows),
        "all_emitted_certificates_verified": True, "elapsed_seconds": time.perf_counter() - began,
    }
    _dump(summary, output / "summary.json")
    with (output / "summary.csv").open("w", newline="") as stream:
        fields = ["name", "seed", "placement_upper_bound", "greedy", "fixed", "fixed_expanded", "minimum_headroom",
                  "headroom_status", "static_hosts", "static_route", "checked_hosts", "checked_status", "cuts"]
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        for r in rows:
            writer.writerow({"name": r["name"], "seed": r["seed"], "placement_upper_bound": r["placement_upper_bound"],
                "greedy": r["greedy"]["status"], "fixed": r["fixed"]["status"], "fixed_expanded": r["fixed"]["expanded"],
                "minimum_headroom": r["headroom"]["level"] if r["headroom"]["status"] == "found" else "",
                "headroom_status": r["headroom"]["status"], "static_hosts": r["static_endpoint"]["active_hosts"],
                "static_route": r["static_endpoint"]["route"]["status"] if r["static_endpoint"]["route"] else "",
                "checked_hosts": r["optimized"]["active_hosts"], "checked_status": r["optimized"]["status"], "cuts": r["optimized"]["cuts"]})
    return summary
