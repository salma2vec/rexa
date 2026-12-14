"""Plan within independent factors and compose their serial routes."""
from __future__ import annotations
import time
from .factor import factorize
from .model import parse_level
from .search import plan, minimum_headroom, _budget
from .exact import exact_reachable_optimum


def lift_paths(instance, factors, paths):
    current = list(instance.start)
    route = [tuple(current)]
    for factor, path in zip(factors, paths):
        for state in path[1:]:
            for w, h in zip(factor.workloads, state):
                current[w] = factor.hosts[h]
            route.append(tuple(current))
    return route


def factored_plan(instance, level=0, *, max_states=100000, timeout_seconds=30):
    level = parse_level(level)
    _, deadline = _budget(max_states, timeout_seconds)
    factors = factorize(instance)
    entries = [{**f.to_dict(), "certificate": None} for f in factors]
    paths, remaining, kind = [], max_states, "factored_path"
    for factor, entry in zip(factors, entries):
        seconds = deadline - time.perf_counter()
        if remaining <= 0 or seconds <= 0:
            return {"status": "unknown", "certificate": None, "reason": "aggregate search budget reached"}
        result = plan(factor.instance, level, max_states=remaining, timeout_seconds=seconds)
        remaining -= max(1, result.expanded)
        if result.status == "unknown":
            return {"status": "unknown", "certificate": None, "reason": result.reason}
        entry["certificate"] = result.certificate
        if result.status == "unreachable":
            kind = "factored_obstruction"
            for previous in entries:
                if previous is not entry:
                    previous["certificate"] = None
            break
        paths.append(result.path)
    certificate = {"schema_version": 1, "kind": kind, "instance_sha256": instance.fingerprint(),
                   "level": str(level), "factors": entries}
    route = lift_paths(instance, factors, paths) if kind == "factored_path" else []
    return {"status": "found" if route else "unreachable", "certificate": certificate,
            "path": [list(s) for s in route], "factor_count": len(factors),
            "scope": "serial routes over independently constrained resource factors"}


def factored_headroom(instance, *, max_states=100000, timeout_seconds=30):
    """The shared scalar threshold is the maximum exact local threshold."""
    _, deadline = _budget(max_states, timeout_seconds)
    factors = factorize(instance)
    entries = [{**f.to_dict(), "certificate": None} for f in factors]
    paths, levels, remaining = [], [], max_states
    kind = "factored_minimum"
    for factor, entry in zip(factors, entries):
        seconds = deadline - time.perf_counter()
        if remaining <= 0 or seconds <= 0:
            return {"status": "unknown", "certificate": None, "reason": "aggregate search budget reached"}
        result = minimum_headroom(factor.instance, max_states=remaining, timeout_seconds=seconds)
        remaining -= max(1, result.expanded)
        if result.status == "unknown":
            return {"status": "unknown", "certificate": None, "reason": result.reason}
        entry["certificate"] = result.certificate
        if result.status == "unreachable":
            kind = "factored_headroom_obstruction"
            for previous in entries:
                if previous is not entry:
                    previous["certificate"] = None
            break
        levels.append(result.level); paths.append(result.path)
    level = str(max(levels)) if kind == "factored_minimum" else None
    certificate = {"schema_version": 1, "kind": kind, "instance_sha256": instance.fingerprint(),
                   "level": level, "factors": entries}
    route = lift_paths(instance, factors, paths) if kind == "factored_minimum" else []
    return {"status": "found" if route else "unreachable", "level": level,
            "certificate": certificate, "path": [list(s) for s in route],
            "factor_count": len(factors), "scope": "exact minimum of one shared scalar headroom family"}


def factored_optimum(instance, level=0, *, drained_hosts=(), max_states=100000, timeout_seconds=30):
    """Combine additive endpoint objectives over independent resource factors."""
    level = parse_level(level)
    drains = tuple(drained_hosts)
    if len(set(drains)) != len(drains) or any(type(h) is not int or not 0 <= h < len(instance.hosts) for h in drains):
        raise ValueError("drained_hosts must contain distinct valid host indices")
    _, deadline = _budget(max_states, timeout_seconds)
    factors = factorize(instance)
    entries = [{**f.to_dict(), "certificate": None} for f in factors]
    results, remaining = [], max_states
    for factor, entry in zip(factors, entries):
        seconds = deadline - time.perf_counter()
        if remaining <= 0 or seconds <= 0:
            return {"status": "unknown", "certificate": None, "reason": "aggregate search budget reached"}
        local_drains = tuple(i for i, h in enumerate(factor.hosts) if h in drains)
        result = exact_reachable_optimum(factor.instance, level, drained_hosts=local_drains,
                                        max_states=remaining, timeout_seconds=seconds)
        remaining -= len(result["states"])
        if result["status"] == "unknown":
            return {"status": "unknown", "certificate": None, "reason": "local component is incomplete"}
        if result["status"] == "infeasible":
            entry["certificate"] = result["artifact"]["certificate"]
            cert = {"schema_version": 1, "kind": "factored_infeasible",
                    "instance_sha256": instance.fingerprint(), "level": str(level),
                    "factors": entries, "drained_hosts": sorted(drains)}
            return {"status": "infeasible", "certificate": cert, "instance": instance.to_dict()}
        results.append(result)
    route = lift_paths(instance, factors, [r["path"] for r in results])
    target_instance = instance.with_goal(route[-1])
    for entry, result in zip(entries, results):
        entry["instance"] = result["artifact"]["instance"]
        entry["certificate"] = result["artifact"]["certificate"]
    objective = [sum(r["objective"][i] for r in results) for i in range(2)]
    cert = {"schema_version": 1, "kind": "factored_optimum", "instance_sha256": target_instance.fingerprint(),
            "level": str(level), "factors": entries, "objective": objective, "drained_hosts": sorted(drains)}
    return {"status": "optimal", "certificate": cert, "instance": target_instance.to_dict(),
            "objective": objective, "path": [list(s) for s in route],
            "factor_count": len(factors), "enumerated_states": sum(len(r["states"]) for r in results),
            "scope": "exact reachable endpoint optimum; serial route cost is not optimized"}
