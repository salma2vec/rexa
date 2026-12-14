"""Optimize endpoints over an explicitly closed reachable component."""
from __future__ import annotations

from .component import reachable_component
from .model import Instance, migration_cost


def endpoint_objective(instance: Instance, state):
    """Lexicographic active hosts, then net moved workload cost.

    This is an endpoint objective. Intermediate transfers and repeated moves
    are accounted separately in ``migration_cost``.
    """
    return (len(set(state)), sum(w.move_cost for i, w in enumerate(instance.workloads)
                                if state[i] != instance.start[i]))


def exact_reachable_optimum(instance: Instance, level=0, *, drained_hosts=(),
                            max_states=100000, timeout_seconds=30):
    drains = tuple(drained_hosts)
    if (len(set(drains)) != len(drains) or
        any(type(h) is not int or not 0 <= h < len(instance.hosts) for h in drains)):
        raise ValueError("drained_hosts must contain distinct valid host indices")
    component = reachable_component(instance, level, max_states=max_states,
                                    timeout_seconds=timeout_seconds)
    feasible = [s for s in component.states if not set(s).intersection(drains)]
    best = min(feasible, key=lambda s: (endpoint_objective(instance, s), s)) if feasible else None
    path = component.path_to(best) if best is not None else []
    cost = sum(migration_cost(instance, a, b) for a, b in zip(path, path[1:]))
    complete = component.status == "complete"
    result = {
        "status": ("optimal" if best is not None else "infeasible") if complete else "unknown",
        "level": str(component.level), "target": None if best is None else list(best),
        "objective": None if best is None else list(endpoint_objective(instance, best)),
        "path": [list(s) for s in path], "migration_cost": cost if path else None,
        "states": [list(s) for s in component.states], "expanded": component.expanded,
        "drained_hosts": sorted(drains), "complete": complete,
        "scope": "endpoint lexicographic optimum; route cost is feasible, not optimized",
    }
    result["artifact"] = None
    if complete:
        target_instance = instance.with_goal(best) if best is not None else instance
        certificate = {
            "schema_version": 1, "instance_sha256": target_instance.fingerprint(),
            "kind": "reachable_optimum" if best is not None else "reachable_infeasible",
            "level": str(component.level), "states": result["states"], "drained_hosts": sorted(drains),
        }
        if best is not None:
            certificate.update(path=result["path"], cost=cost, objective=result["objective"])
        result["artifact"] = {"schema_version": 1, "instance": target_instance.to_dict(),
                              "certificate": certificate, "result": {"status": result["status"]}}
    return result
