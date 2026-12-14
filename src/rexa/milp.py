"""Numerical endpoint optimization with exactly checked assignments and graph cuts.

HiGHS is an untrusted numerical optimizer here. Its reports are kept separate from
the independent path / closed-component evidence. A static endpoint does not imply
that the endpoint can be reached through legal serial migrations.
"""
from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
import math
import operator
import time
from typing import Any

from .model import Instance, State, legal_state, parse_level
from .search import plan

INTEGRALITY_TOLERANCE = 1e-7
MAX_CUT_STATES = 200_000


@dataclass(frozen=True)
class EndpointResult:
    status: str
    state: State | None
    active_hosts: int | None
    moved_cost: int | None
    solver_status: int | None
    objective: int | None
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "state": list(self.state) if self.state is not None else None,
            "active_hosts": self.active_hosts,
            "moved_cost": self.moved_cost,
            "solver_status": self.solver_status,
            "objective": self.objective,
            "reason": self.reason,
        }


def _no_endpoint(status: str, reason: str, solver_status: int | None = None) -> EndpointResult:
    return EndpointResult(status, None, None, None, solver_status, None, reason)


def _seconds(value: float, label: str) -> float:
    if type(value) not in (int, float):
        raise ValueError(f"{label} must be a finite nonnegative number")
    try:
        result = float(value)
    except OverflowError as error:
        raise ValueError(f"{label} must be a finite nonnegative number") from error
    if not math.isfinite(result) or result < 0:
        raise ValueError(f"{label} must be a finite nonnegative number")
    return result


def _drains(instance: Instance, values) -> tuple[int, ...]:
    if not isinstance(values, (tuple, list, set, frozenset)):
        raise ValueError("drained_hosts must be a collection of integer host indices")
    if any(type(h) is not int or not 0 <= h < len(instance.hosts) for h in values):
        raise ValueError("drained_hosts contains an invalid host index")
    if len(set(values)) != len(values):
        raise ValueError("drained_hosts must not contain duplicates")
    return tuple(sorted(values))


def _independent_verify(instance: Instance, certificate: dict, *, max_states: int):
    # Keep the optional optimization module importable without eager solver imports.
    from .verify import verify

    return verify(instance, certificate, max_states=max_states)


def _checked_cuts(instance: Instance, level: Fraction, cuts) -> list[dict]:
    if not isinstance(cuts, (tuple, list)):
        raise ValueError("cuts must be a sequence of component-cut certificates or artifacts")
    checked = []
    for item in cuts:
        if not isinstance(item, dict):
            raise ValueError("a cut must be an object")
        wrapped = "certificate" in item
        if wrapped:
            if set(item) != {"schema_version", "instance", "certificate", "result"}:
                raise ValueError("cut artifact has missing or unrecognized fields")
            if type(item["schema_version"]) is not int or item["schema_version"] != 1:
                raise ValueError("unsupported cut artifact schema")
            certificate = item["certificate"]
        else:
            certificate = item
        if not isinstance(certificate, dict) or certificate.get("kind") != "component_cut":
            raise ValueError("only independently checked component_cut certificates may constrain MILP")
        target = certificate.get("target")
        if (type(target) is not list or len(target) != len(instance.workloads)
                or any(type(h) is not int or not 0 <= h < len(instance.hosts) for h in target)):
            raise ValueError("cut target must contain one integer host index per workload")
        target_instance = instance.with_goal(tuple(target))
        if wrapped:
            embedded = Instance.from_dict(item["instance"])
            if embedded.fingerprint() != target_instance.fingerprint():
                raise ValueError("cut artifact describes a different model, start, or target")
        if parse_level(certificate.get("level")) != level:
            raise ValueError("a component cut is valid only at its checked headroom level")
        verification = _independent_verify(
            target_instance, certificate, max_states=MAX_CUT_STATES,
        )
        if not verification.valid:
            raise ValueError(f"independent cut verification failed: {verification.message}")
        # Copy the only values consumed by the numerical model; metadata has no authority.
        checked.append({"target": tuple(target), "match_bound": certificate["match_bound"]})
    return checked


def _solve_milp(**kwargs):
    from scipy.optimize import milp

    return milp(**kwargs)


def _problem(instance: Instance, level: Fraction, drained: tuple[int, ...], cuts: list[dict]):
    import numpy as np
    from scipy.optimize import Bounds, LinearConstraint
    from scipy.sparse import coo_matrix

    n, m = len(instance.workloads), len(instance.hosts)
    variables = n * m + m
    weight = 1 + sum(work.move_cost for work in instance.workloads)
    objective = np.zeros(variables, dtype=float)
    lower = np.zeros(variables, dtype=float)
    upper = np.ones(variables, dtype=float)
    for i, work in enumerate(instance.workloads):
        for h in range(m):
            objective[i * m + h] = work.move_cost if h != instance.start[i] else 0
            if h not in work.allowed_hosts or h in drained:
                upper[i * m + h] = 0
    objective[n * m:] = weight
    for h in drained:
        upper[n * m + h] = 0

    row_indices, columns, coefficients = [], [], []
    row_lower, row_upper = [], []

    def add_row(entries, minimum=-math.inf, maximum=math.inf):
        row = len(row_lower)
        for column, coefficient in entries:
            if coefficient:
                row_indices.append(row)
                columns.append(column)
                coefficients.append(float(coefficient))
        row_lower.append(float(minimum))
        row_upper.append(float(maximum))

    for i in range(n):
        add_row(((i * m + h, 1) for h in range(m)), minimum=1, maximum=1)
    for h, host in enumerate(instance.hosts):
        for r in range(len(instance.resources)):
            add_row(((i * m + h, work.demand[r]) for i, work in enumerate(instance.workloads)),
                    maximum=host.capacity[r] + level * host.headroom[r])
        for i in range(n):
            add_row(((i * m + h, 1), (n * m + h, -1)), maximum=0)
        add_row([(n * m + h, 1)] + [(i * m + h, -1) for i in range(n)], maximum=0)
    for pool in instance.pools:
        for r in range(len(instance.resources)):
            add_row(((i * m + h, work.demand[r])
                     for i, work in enumerate(instance.workloads) for h in pool.hosts),
                    maximum=pool.capacity[r] + level * pool.headroom[r])
    groups: dict[str, list[int]] = {}
    for i, work in enumerate(instance.workloads):
        if work.anti_affinity is not None:
            groups.setdefault(work.anti_affinity, []).append(i)
    for members in groups.values():
        for h in range(m):
            add_row(((i * m + h, 1) for i in members), maximum=1)
    for cut in cuts:
        add_row(((i * m + h, 1) for i, h in enumerate(cut["target"])),
                maximum=cut["match_bound"])

    matrix = coo_matrix((coefficients, (row_indices, columns)),
                        shape=(len(row_lower), variables)).tocsc()
    return {
        "c": objective,
        "integrality": np.ones(variables, dtype=int),
        "bounds": Bounds(lower, upper),
        "constraints": LinearConstraint(matrix, np.asarray(row_lower), np.asarray(row_upper)),
    }


def _assignment(instance: Instance, level: Fraction, drained, cuts, values) -> State:
    import numpy as np

    n, m = len(instance.workloads), len(instance.hosts)
    raw = np.asarray(values)
    if np.iscomplexobj(raw):
        raise ValueError("solver assignment contains complex values")
    try:
        vector = np.asarray(raw, dtype=float)
    except (TypeError, ValueError) as error:
        raise ValueError("solver assignment is not numeric") from error
    if vector.shape != (n * m + m,) or not np.isfinite(vector).all():
        raise ValueError("solver assignment is truncated, malformed, or nonfinite")
    if (vector < 0).any() or (vector > 1).any():
        raise ValueError("solver assignment is outside binary variable bounds")
    rounded = np.rint(vector)
    if (np.abs(vector - rounded) > INTEGRALITY_TOLERANCE).any():
        raise ValueError("solver assignment is nonintegral")
    binary = rounded.astype(int)
    rows = binary[:n * m].reshape(n, m)
    if not (rows.sum(axis=1) == 1).all():
        raise ValueError("solver assignment does not assign every workload exactly once")
    state = tuple(int(row.argmax()) for row in rows)
    if any(int(binary[n * m + h]) != int(h in state) for h in range(m)):
        raise ValueError("solver host-activation variables do not match the assignment")
    if any(h in drained for h in state):
        raise ValueError("solver assignment occupies a drained endpoint host")
    if not legal_state(instance, state, level):
        raise ValueError("solver assignment fails exact capacity, pool, affinity, or allowed-host checks")
    for cut in cuts:
        if sum(a == b for a, b in zip(state, cut["target"])) > cut["match_bound"]:
            raise ValueError("solver assignment violates an independently checked component cut")
    return state


def endpoint(instance: Instance, level=Fraction(0), drained_hosts=(), cuts=(), time_limit=10) -> EndpointResult:
    """Optimize a static layout; status ``feasible`` does not certify optimality.

    Variables are bundle-major x[i,h], followed by y[h]. The integer weight
    1 + sum(move_cost) makes active-host count lexicographically primary. HiGHS
    sees floating coefficients; the returned layout and objective are checked
    with exact arithmetic. Drains constrain the endpoint, not intermediate moves.
    """
    if not isinstance(instance, Instance):
        raise ValueError("endpoint requires an Instance")
    level = parse_level(level)
    drained = _drains(instance, drained_hosts)
    deadline = time.monotonic() + _seconds(time_limit, "time_limit")
    if time.monotonic() >= deadline:
        return _no_endpoint("unknown", "Endpoint time budget exhausted before optimization")
    try:
        checked_cuts = _checked_cuts(instance, level, cuts)
    except (TypeError, ValueError, KeyError) as error:
        return _no_endpoint("rejected", f"Cut rejected: {error}")
    try:
        problem = _problem(instance, level, drained, checked_cuts)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return _no_endpoint("unknown", "Endpoint time budget exhausted before solver execution")
        result = _solve_milp(**problem, options={"time_limit": remaining, "mip_rel_gap": 0.0})
    except ImportError:
        return _no_endpoint("unknown", "MILP dependencies unavailable; install the milp extra")
    except (ValueError, RuntimeError, OverflowError) as error:
        return _no_endpoint("unknown", f"Numerical endpoint solver failed: {error}")
    raw_status = getattr(result, "status", None)
    try:
        if isinstance(raw_status, bool):
            raise TypeError
        solver_status = int(operator.index(raw_status))
    except TypeError:
        return _no_endpoint("rejected", "Solver returned an unrecognized status")
    if solver_status == 2:
        return _no_endpoint(
            "infeasible_reported", "HiGHS reported infeasibility; no independent infeasibility proof",
            solver_status,
        )
    if solver_status not in (0, 1):
        return _no_endpoint("unknown", "HiGHS returned no usable optimization status", solver_status)
    if getattr(result, "x", None) is None:
        status = "unknown" if solver_status == 1 else "rejected"
        return _no_endpoint(status, "Solver returned no assignment", solver_status)
    try:
        state = _assignment(instance, level, drained, checked_cuts, result.x)
    except (TypeError, ValueError, OverflowError) as error:
        return _no_endpoint("rejected", f"Solver assignment rejected: {error}", solver_status)
    active = len(set(state))
    moved = sum(work.move_cost for i, work in enumerate(instance.workloads)
                if state[i] != instance.start[i])
    weight = 1 + sum(work.move_cost for work in instance.workloads)
    reason = "Exact-feasible assignment; HiGHS optimality report is numerical, not independently proved"
    if solver_status == 1:
        reason = "Exact-feasible incumbent after solver limit; endpoint optimality is unknown"
    return EndpointResult("feasible", state, active, moved, solver_status, weight * active + moved, reason)


def _artifact(instance, certificate, metadata):
    return {"schema_version": 1, "instance": instance.to_dict(),
            "certificate": certificate, "result": metadata}


def optimize_reachable(instance: Instance, level=Fraction(0), drained_hosts=(),
                       max_rounds=12, max_states=100000, timeout_seconds=30) -> dict[str, Any]:
    """Alternate endpoint MILP and exact planning, adding only independently valid cuts.

    Wall-clock checks are cooperative between stages. Solver and planner receive
    the remaining time; independent certificate checking is not preempted.
    """
    if not isinstance(instance, Instance):
        raise ValueError("optimize_reachable requires an Instance")
    level = parse_level(level)
    drained = _drains(instance, drained_hosts)
    for value, name in ((max_rounds, "max_rounds"), (max_states, "max_states")):
        if type(value) is not int or value < 0:
            raise ValueError(f"{name} must be a nonnegative integer")
    started = time.monotonic()
    deadline = started + _seconds(timeout_seconds, "timeout_seconds")
    cut_artifacts, round_log = [], []
    final_endpoint = None
    target_instance = None
    expanded = 0

    def finish(status, reason, path_artifact=None):
        return {
            "status": status, "reason": reason, "level": str(level),
            "endpoint": final_endpoint.to_dict() if final_endpoint is not None else None,
            "target_instance": target_instance.to_dict() if target_instance is not None else None,
            "path_artifact": path_artifact, "cut_artifacts": cut_artifacts,
            "rounds": len(round_log), "round_log": round_log, "expanded": expanded,
            "elapsed_seconds": time.monotonic() - started,
            "scope": {
                "objective": "Active endpoint hosts first, then workload cost moved from the start",
                "endpoint_authority": "Numerical HiGHS report; no independently proved MILP optimum or infeasibility",
                "path_authority": "Independent execution check under the declared serial migration model",
                "cut_authority": "Independently checked closed-component Hamming bounds at this exact level",
                "drains": "Endpoint exclusions; intermediate migrations may use a drained host",
                "budgets": "Shared round / expansion limits and cooperative wall-clock deadline",
            },
        }

    if not legal_state(instance, instance.start, level):
        return finish("rejected", "Start placement is infeasible at the requested level")
    for round_number in range(1, max_rounds + 1):
        remaining = deadline - time.monotonic()
        if remaining <= 0 or expanded >= max_states:
            return finish("unknown", "Optimization time or planning-state budget exhausted")
        target_instance = None
        final_endpoint = endpoint(instance, level=level, drained_hosts=drained,
                                  cuts=cut_artifacts, time_limit=min(10.0, remaining))
        record = {"round": round_number, "endpoint": final_endpoint.to_dict()}
        round_log.append(record)
        if final_endpoint.status == "infeasible_reported":
            return finish("solver_infeasible_reported", final_endpoint.reason)
        if final_endpoint.status != "feasible":
            return finish(final_endpoint.status, final_endpoint.reason)
        target_instance = instance.with_goal(final_endpoint.state)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return finish("unknown", "Optimization time budget exhausted before planning")
        result = plan(target_instance, level=level, max_states=max_states - expanded,
                      timeout_seconds=remaining)
        expanded += result.expanded
        record["search"] = result.to_dict()
        if result.status == "unknown":
            return finish("unknown", result.reason)
        expected_kind = "path" if result.status == "found" else "closed_component"
        if (result.status not in {"found", "unreachable"}
                or not isinstance(result.certificate, dict)
                or result.certificate.get("kind") != expected_kind):
            return finish("rejected", "Planner returned no certificate of the required kind")
        verification = _independent_verify(target_instance, result.certificate, max_states=max_states)
        record["verification"] = verification.to_dict()
        if not verification.valid:
            return finish("rejected", f"Planner certificate failed independent verification: {verification.message}")
        if result.status == "found":
            artifact = _artifact(target_instance, result.certificate,
                                 {"verification": verification.to_dict(),
                                  "endpoint": final_endpoint.to_dict(), "search": result.to_dict()})
            return finish("found", "Reachable endpoint with independently checked path", artifact)

        states = [list(state) for state in result.certificate["states"]]
        target = list(final_endpoint.state)
        match_bound = max(sum(a == b for a, b in zip(state, target)) for state in states)
        cut = {"schema_version": 1, "kind": "component_cut",
               "instance_sha256": target_instance.fingerprint(), "level": str(level),
               "states": states, "target": target, "match_bound": match_bound}
        cut_verification = _independent_verify(target_instance, cut, max_states=max_states)
        record["cut_verification"] = cut_verification.to_dict()
        if not cut_verification.valid:
            return finish("rejected", f"Derived cut failed independent verification: {cut_verification.message}")
        cut_artifacts.append(_artifact(target_instance, cut,
                                       {"verification": cut_verification.to_dict(),
                                        "source": "checked closed-component Hamming bound"}))
    return finish("unknown", "Optimization round budget exhausted")
