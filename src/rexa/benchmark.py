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

from .model import Host, Instance, Pool, Workload, load_instance, parse_level, transition_level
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
    """A complete host network whose placement search exceeds the stored-state limit."""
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


def _certificate_bytes(certificate):
    return len(json.dumps(certificate, sort_keys=True, separators=(",", ":"), allow_nan=False).encode())


def _checked_result(instance, result, directory, label, max_states, *, query="fixed"):
    expected_kinds = {
        "fixed": {"found": "path", "unreachable": "closed_component"},
        "headroom": {"found": "minimum_headroom", "unreachable": "headroom_unreachable"},
    }
    if query not in expected_kinds:
        raise ValueError("query must be fixed or headroom")
    prefix = f"{instance.name}/{label}"
    if result.status not in {"found", "unreachable", "unknown"}:
        raise RuntimeError(f"{prefix}: unrecognized search status")
    if result.status == "unknown":
        if result.certificate is not None:
            raise RuntimeError(f"{prefix}: unknown search output must not contain a proof")
        if result.cost is not None or result.path:
            raise RuntimeError(f"{prefix}: unknown search output must not report a route or cost")
        expected_level = Fraction(0) if query == "fixed" else None
        if result.level != expected_level:
            raise RuntimeError(f"{prefix}: unknown search level differs from the requested query")
    else:
        expected_kind = expected_kinds[query][result.status]
        if not isinstance(result.certificate, dict) or result.certificate.get("kind") != expected_kind:
            raise RuntimeError(f"{prefix}: {result.status} requires a {expected_kind} certificate")

    check_started = time.perf_counter()
    checked = verify(instance, result.certificate, max_states=max(200000, 2 * max_states + 1)) \
        if result.certificate is not None else None
    check_seconds = time.perf_counter() - check_started if checked is not None else None
    if checked is not None and not checked.valid:
        raise RuntimeError(f"{prefix}: generated certificate rejected: {checked.message}")
    metadata_result = result.to_dict()
    if checked is not None:
        if query == "fixed" and checked.level != Fraction(0):
            raise RuntimeError(f"{prefix}: certificate level differs from the requested zero-headroom query")
        if result.level != checked.level or (result.level is not None and not isinstance(result.level, Fraction)):
            raise RuntimeError(f"{prefix}: reported level differs from verified evidence")
        if result.cost != checked.cost or (result.cost is not None and type(result.cost) is not int):
            raise RuntimeError(f"{prefix}: reported cost differs from verified evidence")
        certified_path = result.certificate["path"] if result.status == "found" else []
        if [list(state) for state in result.path] != certified_path:
            raise RuntimeError(f"{prefix}: reported path differs from verified evidence")
        # Summary metrics are taken from accepted evidence, not descriptive metadata.
        metadata_result.update({"status": result.status, "path": certified_path,
                                "level": str(checked.level) if checked.level is not None else None,
                                "cost": checked.cost, "certificate_kind": checked.kind})
    artifact = {"schema_version": 1, "instance": instance.to_dict(),
                "certificate": result.certificate,
                "result": {**metadata_result, "verification": checked.to_dict() if checked else None}}
    _dump(artifact, directory / (label + ".json"))
    certificate_bytes = _certificate_bytes(result.certificate) if result.certificate is not None else 0
    return {**metadata_result, "verification": checked.to_dict() if checked else None,
            "verification_seconds": check_seconds, "certificate_bytes": certificate_bytes,
            "artifact": label + ".json"}


def _endpoint_claim(instance, endpoint_result):
    """Check accounting only; an endpoint remains a candidate without a checked path."""
    if endpoint_result is None:
        return None
    if not isinstance(endpoint_result, dict):
        raise RuntimeError("optimizer endpoint must be an object")
    state = endpoint_result.get("state")
    if state is None:
        if endpoint_result.get("status") == "feasible":
            raise RuntimeError("feasible optimizer endpoint has no state")
        return None
    if (type(state) is not list or len(state) != len(instance.workloads)
            or any(type(h) is not int or not 0 <= h < len(instance.hosts) for h in state)):
        raise RuntimeError("optimizer endpoint state is malformed")
    if endpoint_result.get("status") != "feasible":
        raise RuntimeError("optimizer endpoint state contradicts its status")
    active = len(set(state))
    moved = sum(work.move_cost for i, work in enumerate(instance.workloads) if state[i] != instance.start[i])
    objective = (1 + sum(work.move_cost for work in instance.workloads)) * active + moved
    for field, value in (("active_hosts", active), ("moved_cost", moved), ("objective", objective)):
        if type(endpoint_result.get(field)) is not int or endpoint_result[field] != value:
            raise RuntimeError(f"optimizer endpoint {field} differs from its state")
    return {"state": list(state), "active_hosts": active, "moved_cost": moved, "objective": objective}


def _optimizer_artifact(instance, artifact, kind, max_states, *, state=None):
    if (not isinstance(artifact, dict)
            or set(artifact) != {"schema_version", "instance", "certificate", "result"}
            or type(artifact["schema_version"]) is not int or artifact["schema_version"] != 1):
        raise RuntimeError("optimizer proof artifact is missing or malformed")
    certificate = artifact["certificate"]
    if not isinstance(certificate, dict) or certificate.get("kind") != kind:
        raise RuntimeError(f"optimizer artifact requires a {kind} certificate")
    if kind == "component_cut":
        state = certificate.get("target")
    if (type(state) is not list or len(state) != len(instance.workloads)
            or any(type(h) is not int or not 0 <= h < len(instance.hosts) for h in state)):
        raise RuntimeError("optimizer artifact target state is malformed")
    expected = instance.with_goal(tuple(state))
    try:
        model = Instance.from_dict(artifact["instance"])
    except (TypeError, ValueError, KeyError) as error:
        raise RuntimeError("optimizer artifact instance is malformed") from error
    if model.fingerprint() != expected.fingerprint():
        raise RuntimeError("optimizer artifact is not linked to the requested model/start and endpoint")
    check = verify(model, certificate, max_states=max(200000, 2 * max_states + 1))
    if not check.valid:
        raise RuntimeError(f"optimizer artifact rejected: {check.message}")
    if check.level != Fraction(0):
        raise RuntimeError("optimizer artifact level differs from the requested zero-headroom query")
    return model, check


def _checked_optimizer(instance, integrated, max_states):
    began = time.perf_counter()
    allowed_statuses = {"found", "unknown", "solver_infeasible_reported", "rejected"}
    if not isinstance(integrated, dict) or integrated.get("status") not in allowed_statuses:
        raise RuntimeError("unrecognized optimizer result status")
    try:
        level = parse_level(integrated.get("level"))
    except (TypeError, ValueError) as error:
        raise RuntimeError("optimizer result level is malformed") from error
    if level != Fraction(0):
        raise RuntimeError("optimizer result level differs from the requested zero-headroom query")
    candidate = _endpoint_claim(instance, integrated.get("endpoint"))
    if candidate is not None:
        try:
            target = Instance.from_dict(integrated.get("target_instance"))
        except (TypeError, ValueError, KeyError) as error:
            raise RuntimeError("optimizer target instance is missing or malformed") from error
        if target.fingerprint() != instance.with_goal(tuple(candidate["state"])).fingerprint():
            raise RuntimeError("optimizer target instance differs from its endpoint and requested model")
    elif integrated.get("target_instance") is not None:
        raise RuntimeError("optimizer target instance has no corresponding endpoint")

    cuts = integrated.get("cut_artifacts")
    if type(cuts) is not list:
        raise RuntimeError("optimizer cut artifacts must be an array")
    cut_checks = []
    certificate_bytes = 0
    for artifact in cuts:
        _, check = _optimizer_artifact(instance, artifact, "component_cut", max_states)
        cut_checks.append(check.to_dict())
        certificate_bytes += _certificate_bytes(artifact["certificate"])

    path_artifact = integrated.get("path_artifact")
    checked = None
    model = None
    if integrated["status"] == "found":
        if candidate is None:
            raise RuntimeError("found optimizer result requires a feasible endpoint")
        model, checked = _optimizer_artifact(instance, path_artifact, "path", max_states,
                                             state=candidate["state"])
        certificate_bytes += _certificate_bytes(path_artifact["certificate"])
    elif path_artifact is not None:
        raise RuntimeError("non-found optimizer result must not report a checked path")
    return {
        "active_hosts": candidate["active_hosts"] if checked else None,
        "state": candidate["state"] if checked else None,
        "moved_cost": candidate["moved_cost"] if checked else None,
        "route_cost": checked.cost if checked else None,
        "target_instance_sha256": model.fingerprint() if model else None,
        "candidate_active_hosts": candidate["active_hosts"] if candidate else None,
        "candidate_state": candidate["state"] if candidate else None,
        "candidate_moved_cost": candidate["moved_cost"] if candidate else None,
        "verification": {"path": checked.to_dict() if checked else None, "cuts": cut_checks},
        "verification_seconds": time.perf_counter() - began,
        "certificate_bytes": certificate_bytes,
    }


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
    checked_optimizer = _checked_optimizer(instance, integrated, max_states)
    _dump(integrated, directory / "optimized.json")
    row = {
        "name": instance.name, "seed": seed, "instance_sha256": instance.fingerprint(),
        "hosts": len(instance.hosts), "workloads": len(instance.workloads), "resources": len(instance.resources),
        "placement_upper_bound": math.prod(len(w.allowed_hosts) for w in instance.workloads),
        "budget": {"max_states": max_states, "timeout_seconds_per_method": timeout_seconds},
        "greedy": direct_greedy(instance),
        "fixed": _checked_result(instance, fixed, directory, "fixed", max_states),
        "headroom": _checked_result(instance, threshold, directory, "headroom", max_states, query="headroom"),
        "static_endpoint": {**static.to_dict(), "elapsed_seconds": static_seconds, "route": static_path},
        "optimized": {
            "status": integrated["status"], "reason": integrated["reason"], "rounds": integrated["rounds"],
            "cuts": len(integrated["cut_artifacts"]), "expanded": integrated["expanded"],
            **checked_optimizer,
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
        "timing_scope": {
            "fixed_and_headroom": "elapsed_seconds measures search only; verification_seconds is separate",
            "static_endpoint": "elapsed_seconds measures endpoint optimization/exact assignment checking; route has a separate search and verification timer",
            "optimized": "elapsed_seconds includes the internal MILP/planning/certificate-checking loop; verification_seconds measures the additional benchmark-boundary recheck",
            "serialization": "Per-stage timers exclude artifact serialization; suite elapsed_seconds includes all case work and output writing before summary creation",
            "comparison": "Raw elapsed fields cover different work and are not a matched end-to-end speed comparison",
        },
        "time_budget_scope": {
            "fixed_and_headroom": "Each search gets timeout_seconds_per_method independently",
            "static_endpoint_and_route": "Endpoint optimization and its route search each get a separate timeout_seconds_per_method budget; their combined budget is twice that value before verification",
            "optimized": "One shared cooperative deadline across rounds; certificate checking is not preempted",
            "verification": "State-count bounded; standalone benchmark verification is outside search time budgets",
            "greedy": "No time-budget parameter; at most one direct-to-goal move per bundle",
        },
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
                  "headroom_status", "static_hosts", "static_route", "checked_hosts", "candidate_hosts", "checked_status", "cuts"]
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        for r in rows:
            writer.writerow({"name": r["name"], "seed": r["seed"], "placement_upper_bound": r["placement_upper_bound"],
                "greedy": r["greedy"]["status"], "fixed": r["fixed"]["status"], "fixed_expanded": r["fixed"]["expanded"],
                "minimum_headroom": r["headroom"]["level"] if r["headroom"]["status"] == "found" else "",
                "headroom_status": r["headroom"]["status"], "static_hosts": r["static_endpoint"]["active_hosts"],
                "static_route": r["static_endpoint"]["route"]["status"] if r["static_endpoint"]["route"] else "",
                "checked_hosts": r["optimized"]["active_hosts"], "candidate_hosts": r["optimized"]["candidate_active_hosts"],
                "checked_status": r["optimized"]["status"], "cuts": r["optimized"]["cuts"]})
    return summary
