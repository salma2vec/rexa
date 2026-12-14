"""Plan within independent factors and compose their serial routes."""
from __future__ import annotations
import time
from .factor import factorize
from .model import parse_level
from .search import plan, minimum_headroom, _budget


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
