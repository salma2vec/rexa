"""Independent, exact checks of Rexa proof artifacts.

The checker shares the immutable schema and canonical instance hash with the
planner. It does not call the planner's load, feasibility, neighbor, or search
functions. It constructs resident-bundle sets and resource reservations afresh.

``valid=False`` means the supplied certificate was not accepted, including a
malformed certificate or a verification budget limit. It is not a proof that
the underlying reachability claim is false. ``checked_edges`` counts examined
transfer candidates, including candidates rejected by the model. A component
certificate can be exponentially large; ``max_states`` bounds the total number
of state entries in the certificate, not the size of the implicit graph.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from fractions import Fraction
from typing import Any

from .model import Instance, State, parse_level


@dataclass(frozen=True)
class VerificationResult:
    valid: bool
    kind: str | None
    message: str
    checked_states: int = 0
    checked_edges: int = 0
    cost: int | None = None
    level: Fraction | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "valid": self.valid,
            "kind": self.kind,
            "message": self.message,
            "checked_states": self.checked_states,
            "checked_edges": self.checked_edges,
            "cost": self.cost,
            "level": None if self.level is None else str(self.level),
        }


_COMMON = {"schema_version", "kind", "instance_sha256"}
_FIELDS = {
    "path": {"level", "path", "cost"},
    "closed_component": {"level", "states"},
    "minimum_headroom": {"level", "path", "cost", "lower_component"},
    "headroom_unreachable": {"states"},
    "component_cut": {"level", "states", "target", "match_bound"},
    "reachable_optimum": {"level", "states", "path", "cost", "objective", "drained_hosts"},
    "reachable_infeasible": {"level", "states", "drained_hosts"},
}


class _Rejected(ValueError):
    pass


class _Checker:
    def __init__(self, max_states: int):
        self.max_states = max_states
        self.checked_states = 0
        self.checked_edges = 0
        self.kind: str | None = None
        self.level: Fraction | None = None
        self.cost: int | None = None
        self.instance: Instance
        self._stable_cache: dict[State, Fraction | None] = {}

    def _state(self, value: Any, label: str) -> State:
        if type(value) is not list or len(value) != len(self.instance.workloads):
            raise _Rejected(f"{label} must contain one host index per workload")
        if any(type(host) is not int or not 0 <= host < len(self.instance.hosts)
               for host in value):
            raise _Rejected(f"{label} contains an invalid host index")
        return tuple(value)

    def _states(self, value: Any, label: str, *, unique: bool) -> list[State]:
        if type(value) is not list:
            raise _Rejected(f"{label} must be an array of states")
        result = [self._state(state, f"{label}[{index}]")
                  for index, state in enumerate(value)]
        if unique and len(set(result)) != len(result):
            raise _Rejected(f"{label} contains duplicate states")
        return result

    def _reservation_level(self, state: State,
                           transfer: tuple[int, int] | None = None) -> Fraction | None:
        """Rebuild physical residency, then host and pool reservations.

        ``transfer`` is (bundle index, destination host); its source remains in
        ``state``. The migrating bundle is a resident at both ends and incurs
        copy overhead at both ends. Sets preserve logical bundle identity for
        anti-affinity, so two copies of the same bundle do not conflict.
        """
        instance = self.instance
        residents: list[set[int]] = [set() for _ in instance.hosts]
        for index, host in enumerate(state):
            if host not in instance.workloads[index].allowed_hosts:
                return None
            residents[host].add(index)
        overhead_hosts: set[int] = set()
        if transfer is not None:
            moving, destination = transfer
            if destination not in instance.workloads[moving].allowed_hosts:
                return None
            residents[destination].add(moving)
            overhead_hosts = {state[moving], destination}

        dimensions = len(instance.resources)
        loads: list[tuple[int, ...]] = []
        for host, occupants in enumerate(residents):
            groups = [instance.workloads[i].anti_affinity for i in occupants
                      if instance.workloads[i].anti_affinity is not None]
            if len(groups) != len(set(groups)):
                return None
            load = [sum(instance.workloads[i].demand[r] for i in occupants)
                    for r in range(dimensions)]
            if transfer is not None and host in overhead_hosts:
                overhead = instance.workloads[transfer[0]].copy_overhead
                load = [amount + overhead[r] for r, amount in enumerate(load)]
            loads.append(tuple(load))

        # Do not net out a source reservation when both ends belong to a pool.
        constraints = [(loads[j], host.capacity, host.headroom)
                       for j, host in enumerate(instance.hosts)]
        for pool in instance.pools:
            demand = tuple(sum(loads[j][r] for j in pool.hosts)
                           for r in range(dimensions))
            constraints.append((demand, pool.capacity, pool.headroom))

        needed = Fraction(0)
        for demand, capacity, expansion in constraints:
            for amount, limit, increment in zip(demand, capacity, expansion):
                deficit = amount - limit
                if deficit > 0:
                    if increment == 0:
                        return None
                    candidate = Fraction(deficit, increment)
                    if candidate > needed:
                        needed = candidate
        return needed

    def _stable(self, state: State) -> Fraction | None:
        if state in self._stable_cache:
            return self._stable_cache[state]
        return self._reservation_level(state)

    def _transfer(self, source: State, destination: State) -> tuple[Fraction, int] | None:
        self.checked_edges += 1
        changes = [i for i in range(len(source)) if source[i] != destination[i]]
        if len(changes) != 1:
            return None
        moving = changes[0]
        origin, target = source[moving], destination[moving]
        if (min(origin, target), max(origin, target)) not in self._links:
            return None
        requirements = (self._stable(source), self._stable(destination),
                        self._reservation_level(source, (moving, target)))
        if any(value is None for value in requirements):
            return None
        return max(requirements), self.instance.workloads[moving].move_cost

    @staticmethod
    def _admitted(required: Fraction | None, level: Fraction | None,
                  *, strict: bool = False) -> bool:
        if required is None:
            return False
        if level is None:
            return True
        return required < level if strict else required <= level

    def _endpoints(self, level: Fraction | None) -> None:
        for label, state in (("start", self.instance.start), ("goal", self.instance.goal)):
            if not self._admitted(self._stable(state), level):
                raise _Rejected(f"{label} is not stable-feasible at the required level")

    def _path(self, states: list[State], claimed_cost: Any, level: Fraction) -> None:
        if not states or states[0] != self.instance.start or states[-1] != self.instance.goal:
            raise _Rejected("path must begin at the declared start and end at the declared goal")
        if type(claimed_cost) is not int or claimed_cost < 0:
            raise _Rejected("cost must be a nonnegative integer")
        for state in states:
            self.checked_states += 1
            required = self._stable(state)
            if not self._admitted(required, level):
                raise _Rejected("path contains a state that is not stable-feasible at its level")
            self._stable_cache[state] = required
        total = 0
        for source, destination in zip(states, states[1:]):
            edge = self._transfer(source, destination)
            if edge is None or edge[0] > level:
                raise _Rejected("path contains an illegal transfer or exceeds a transfer peak capacity")
            total += edge[1]
        if total != claimed_cost:
            raise _Rejected(f"claimed cost {claimed_cost} differs from recomputed cost {total}")
        self.cost = total

    def _closed(self, states: list[State], level: Fraction | None,
                *, strict: bool = False, exclude_goal: bool = True) -> None:
        members = set(states)
        if self.instance.start not in members:
            raise _Rejected("component must contain the declared start")
        if exclude_goal and self.instance.goal in members:
            raise _Rejected("component must exclude the declared goal")
        for state in states:
            self.checked_states += 1
            required = self._stable(state)
            if not self._admitted(required, level, strict=strict):
                qualifier = "strictly below its level" if strict else "at its required level"
                raise _Rejected(f"component contains a state that is not feasible {qualifier}")
            self._stable_cache[state] = required

        # Enumerate every one-coordinate replacement, independently of the
        # planner's neighbor generation. A legal omitted successor falsifies
        # closure even when it has not yet been explored by a budgeted search.
        for state in states:
            for moving in range(len(self.instance.workloads)):
                for destination in range(len(self.instance.hosts)):
                    if destination == state[moving]:
                        continue
                    successor = state[:moving] + (destination,) + state[moving + 1:]
                    edge = self._transfer(state, successor)
                    if edge is not None and self._admitted(edge[0], level, strict=strict):
                        if successor not in members:
                            raise _Rejected("component is not closed: a legal successor is omitted")

    def check(self, instance: Instance, certificate: Any) -> None:
        if type(self.max_states) is not int or self.max_states <= 0:
            raise _Rejected("max_states must be a positive integer")
        if type(instance) is not Instance:
            raise _Rejected("instance must be a validated Instance")
        # Re-run direct-constructor validation before JSON conversion: otherwise
        # e.g. a mutated bool index could be normalized to host 0 or 1 by to_dict.
        self.instance = replace(instance)
        Instance.from_dict(self.instance.to_dict())
        self._links = frozenset(self.instance.links)
        if type(certificate) is not dict:
            raise _Rejected("certificate must be an object")
        kind = certificate.get("kind")
        if type(kind) is not str or kind not in _FIELDS:
            raise _Rejected("unsupported certificate kind")
        self.kind = kind
        expected = _COMMON | _FIELDS[kind]
        if set(certificate) != expected:
            missing = sorted(expected - set(certificate))
            extra = sorted(set(certificate) - expected, key=str)
            raise _Rejected(f"certificate fields differ: missing {missing}, unknown {extra}")
        if type(certificate["schema_version"]) is not int or certificate["schema_version"] != 1:
            raise _Rejected("unsupported certificate schema")
        if (type(certificate["instance_sha256"]) is not str or
                certificate["instance_sha256"] != self.instance.fingerprint()):
            raise _Rejected("certificate instance fingerprint does not match")
        if "level" in certificate:
            value = certificate["level"]
            if type(value) not in (str, int):
                raise _Rejected("certificate level must be an integer or exact rational string")
            self.level = parse_level(value)

        # Bound all certificate state entries before materializing tuples or
        # sets. Minimum certificates share this budget between witness and cut.
        state_fields = [key for key in ("path", "states", "lower_component") if key in certificate]
        total_entries = 0
        for key in state_fields:
            if type(certificate[key]) is not list:
                raise _Rejected(f"{key} must be an array of states")
            total_entries += len(certificate[key])
        if total_entries > self.max_states:
            raise _Rejected("certificate exceeds the max_states verification budget")

        if kind in ("reachable_optimum", "reachable_infeasible"):
            drains = certificate["drained_hosts"]
            if (type(drains) is not list or any(type(h) is not int or not
                    0 <= h < len(instance.hosts) for h in drains) or len(set(drains)) != len(drains)):
                raise _Rejected("drained_hosts must be distinct valid host indices")
            states = self._states(certificate["states"], "states", unique=True)
            self._closed(states, self.level, exclude_goal=False)
            eligible = [s for s in states if not set(s).intersection(drains)]
            if kind == "reachable_infeasible":
                if eligible:
                    raise _Rejected("a claimed drained-host infeasibility includes an eligible endpoint")
            else:
                path = self._states(certificate["path"], "path", unique=False)
                self._path(path, certificate["cost"], self.level)
                if self.instance.goal not in eligible:
                    raise _Rejected("chosen endpoint is absent or violates drained-host constraints")
                objective = certificate["objective"]
                if (type(objective) is not list or len(objective) != 2 or
                        any(type(v) is not int or v < 0 for v in objective)):
                    raise _Rejected("objective must contain two nonnegative integers")
                def score(s):
                    return (len(set(s)), sum(w.move_cost for i, w in enumerate(instance.workloads)
                                            if s[i] != instance.start[i]))
                if tuple(objective) != score(instance.goal) or tuple(objective) != min(map(score, eligible)):
                    raise _Rejected("claimed endpoint objective is not the exact closed-set minimum")
        elif kind == "path":
            path = self._states(certificate["path"], "path", unique=False)
            self._path(path, certificate["cost"], self.level)
        elif kind == "minimum_headroom":
            self._endpoints(Fraction(0))
            path = self._states(certificate["path"], "path", unique=False)
            lower = self._states(certificate["lower_component"], "lower_component", unique=True)
            self._path(path, certificate["cost"], self.level)
            if self.level == 0:
                if lower:
                    raise _Rejected("a zero-level minimum certificate must have an empty lower component")
            else:
                self._closed(lower, self.level, strict=True)
        else:
            self._endpoints(self.level)
            states = self._states(certificate["states"], "states", unique=True)
            if kind == "component_cut":
                target = self._state(certificate["target"], "target")
                if target != self.instance.goal:
                    raise _Rejected("component_cut target must equal the declared goal")
                bound = certificate["match_bound"]
                if type(bound) is not int or not 0 <= bound < len(target):
                    raise _Rejected("match_bound must be an integer smaller than the workload count")
            self._closed(states, self.level)
            if kind == "component_cut":
                actual = max(sum(a == b for a, b in zip(state, target)) for state in states)
                if bound != actual:
                    raise _Rejected(f"match_bound {bound} differs from recomputed bound {actual}")


def verify(instance: Instance, certificate: Any, max_states: int = 200000) -> VerificationResult:
    """Accept a schema-v1 certificate only after exact independent checks.

    Artifacts must pass their ``certificate`` member here; result metadata is
    never evidence. An expected real-world instance must be supplied by the
    caller when verifying a self-contained artifact against trusted inputs.
    The limits of the declared migration model remain limits of every proof.
    """
    checker = _Checker(max_states)
    try:
        checker.check(instance, certificate)
    except (ValueError, TypeError, KeyError, IndexError, AttributeError, OverflowError) as error:
        return VerificationResult(False, checker.kind, str(error), checker.checked_states,
                                  checker.checked_edges, checker.cost, checker.level)
    return VerificationResult(True, checker.kind, "certificate independently verified",
                              checker.checked_states, checker.checked_edges,
                              checker.cost, checker.level)
