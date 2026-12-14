"""Exact resource model for serial, reversible workload reconfiguration."""
from __future__ import annotations

from dataclasses import dataclass, replace
from fractions import Fraction
from functools import cached_property
import hashlib
import json
from pathlib import Path
from typing import Iterator

State = tuple[int, ...]
MAX_INTEGER = 10**12


def _identifier(value, label: str) -> str:
    if not isinstance(value, str) or not value or value.strip() != value or len(value) > 128:
        raise ValueError(f"{label} must be a nonempty, trimmed string of at most 128 characters")
    return value


def _integer(value, label: str, *, positive=False) -> int:
    if type(value) is not int or value < (1 if positive else 0) or value > MAX_INTEGER:
        raise ValueError(f"{label} must be an integer in the declared nonnegative range")
    return value


def _fields(value, label, required, optional=()):
    if not isinstance(value, dict):
        raise ValueError(f"{label} must be an object")
    missing = set(required) - value.keys()
    extra = value.keys() - set(required) - set(optional)
    if missing or extra:
        raise ValueError(f"{label}: missing {sorted(missing)}, unknown {sorted(extra, key=str)}")


def _vector(value, resources, label):
    if isinstance(value, dict):
        if set(value) != set(resources):
            raise ValueError(f"{label} must contain exactly the declared resources")
        value = [value[key] for key in resources]
    if not isinstance(value, (list, tuple)) or len(value) != len(resources):
        raise ValueError(f"{label} must have one entry per resource")
    return tuple(_integer(x, label) for x in value)


def _array(value, label):
    if not isinstance(value, list):
        raise ValueError(f"{label} must be an array")
    return value


def parse_level(value) -> Fraction:
    """No floating input: resource headroom is represented exactly."""
    if isinstance(value, Fraction):
        result = value
    elif type(value) is int:
        result = Fraction(value)
    elif isinstance(value, str):
        if not value or value.strip() != value or len(value) > 128:
            raise ValueError("level must be a nonnegative rational string")
        # Decimal strings are exact too; exponent notation and signs are not part of the format.
        if any(ch not in "0123456789/." for ch in value):
            raise ValueError("level must be a nonnegative rational string")
        try:
            result = Fraction(value)
        except (ValueError, ZeroDivisionError) as error:
            raise ValueError("invalid rational level") from error
    else:
        raise ValueError("level must be a nonnegative integer, Fraction or rational string")
    if result < 0 or result.numerator > 10**18 or result.denominator > 10**12:
        raise ValueError("level exceeds the exact arithmetic input bounds")
    return result


def level_text(value) -> str:
    return str(parse_level(value))


def reject_duplicate_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def load_json(path):
    return json.loads(Path(path).read_text(), object_pairs_hook=reject_duplicate_keys,
                      parse_constant=lambda value: (_ for _ in ()).throw(ValueError(f"invalid number {value}")))


@dataclass(frozen=True)
class Host:
    id: str
    capacity: tuple[int, ...]
    headroom: tuple[int, ...]


@dataclass(frozen=True)
class Workload:
    id: str
    demand: tuple[int, ...]
    copy_overhead: tuple[int, ...]
    move_cost: int
    allowed_hosts: tuple[int, ...]
    anti_affinity: str | None


@dataclass(frozen=True)
class Pool:
    id: str
    hosts: tuple[int, ...]
    capacity: tuple[int, ...]
    headroom: tuple[int, ...]


@dataclass(frozen=True)
class Instance:
    name: str
    resources: tuple[str, ...]
    hosts: tuple[Host, ...]
    workloads: tuple[Workload, ...]
    pools: tuple[Pool, ...]
    links: tuple[tuple[int, int], ...]
    start: State
    goal: State

    def __post_init__(self):
        _identifier(self.name, "name")
        if type(self.resources) is not tuple or not self.resources:
            raise ValueError("resources must be a nonempty tuple")
        for resource in self.resources:
            _identifier(resource, "resource")
        if len(set(self.resources)) != len(self.resources):
            raise ValueError("resource names must be unique")
        if type(self.hosts) is not tuple or not self.hosts or type(self.workloads) is not tuple or not self.workloads:
            raise ValueError("hosts and workloads must be nonempty tuples")
        if type(self.pools) is not tuple or type(self.links) is not tuple:
            raise ValueError("pools and links must be tuples")
        dimensions = len(self.resources)
        for values, kind in [(self.hosts, Host), (self.workloads, Workload), (self.pools, Pool)]:
            if any(type(item) is not kind for item in values):
                raise ValueError(f"invalid {kind.__name__} object")
            ids = [_identifier(item.id, kind.__name__ + " ID") for item in values]
            if len(set(ids)) != len(ids):
                raise ValueError(f"{kind.__name__} IDs must be unique")
        for host in self.hosts:
            self._validate_vector(host.capacity, dimensions)
            self._validate_vector(host.headroom, dimensions)
        for item in self.workloads:
            self._validate_vector(item.demand, dimensions)
            self._validate_vector(item.copy_overhead, dimensions)
            if not any(item.demand):
                raise ValueError("each workload must demand at least one positive resource")
            _integer(item.move_cost, "migration cost", positive=True)
            self._validate_hosts(item.allowed_hosts, nonempty=True)
            if item.anti_affinity is not None:
                _identifier(item.anti_affinity, "anti-affinity group")
        for pool in self.pools:
            self._validate_hosts(pool.hosts, nonempty=True)
            self._validate_vector(pool.capacity, dimensions)
            self._validate_vector(pool.headroom, dimensions)
        if len(set(self.links)) != len(self.links):
            raise ValueError("migration links must be unique")
        for pair in self.links:
            if type(pair) is not tuple or len(pair) != 2:
                raise ValueError("migration links need two host indices")
            self._validate_hosts(pair, nonempty=True)
            if pair[0] >= pair[1]:
                raise ValueError("migration links must use ordered distinct endpoints")
        for label, state in [("start", self.start), ("goal", self.goal)]:
            if type(state) is not tuple or len(state) != len(self.workloads):
                raise ValueError(f"{label} needs one host index per workload")
            if any(type(h) is not int or not 0 <= h < len(self.hosts) for h in state):
                raise ValueError(f"{label} has an invalid host index")

    @staticmethod
    def _validate_vector(values, dimensions):
        if type(values) is not tuple or len(values) != dimensions:
            raise ValueError("resource vectors must be immutable and dimensionally consistent")
        for value in values:
            _integer(value, "resource entry")

    def _validate_hosts(self, indices, nonempty=False):
        if type(indices) is not tuple or (nonempty and not indices):
            raise ValueError("host indices must be an immutable nonempty tuple")
        if len(set(indices)) != len(indices):
            raise ValueError("host indices must be unique")
        if any(type(h) is not int or not 0 <= h < len(self.hosts) for h in indices):
            raise ValueError("host index outside the instance")

    @cached_property
    def link_set(self):
        return frozenset(self.links)

    @classmethod
    def from_dict(cls, data):
        _fields(data, "instance",
                {"schema_version", "name", "resources", "hosts", "workloads", "start", "goal"},
                {"pools", "links"})
        if type(data["schema_version"]) is not int or data["schema_version"] != 1:
            raise ValueError("unsupported instance schema")
        resources = tuple(_identifier(x, "resource") for x in _array(data["resources"], "resources"))
        if not resources or len(set(resources)) != len(resources):
            raise ValueError("resources must be nonempty and unique")
        zeros = [0] * len(resources)
        hosts = []
        for row in _array(data["hosts"], "hosts"):
            _fields(row, "host", {"id", "capacity"}, {"headroom"})
            hosts.append(Host(_identifier(row["id"], "host ID"),
                              _vector(row["capacity"], resources, "host capacity"),
                              _vector(row.get("headroom", zeros), resources, "host headroom")))
        host_indices = {host.id: index for index, host in enumerate(hosts)}
        if not hosts or len(host_indices) != len(hosts):
            raise ValueError("hosts must be nonempty and unique")

        def host_list(values, label):
            names = _array(values, label)
            if any(not isinstance(name, str) or name not in host_indices for name in names):
                raise ValueError(f"{label} references an unknown host")
            if not names or len(set(names)) != len(names):
                raise ValueError(f"{label} must be nonempty and unique")
            return tuple(sorted(host_indices[name] for name in names))

        workloads = []
        for row in _array(data["workloads"], "workloads"):
            _fields(row, "workload", {"id", "demand"},
                    {"copy_overhead", "move_cost", "allowed_hosts", "anti_affinity"})
            workloads.append(Workload(
                _identifier(row["id"], "workload ID"),
                _vector(row["demand"], resources, "workload demand"),
                _vector(row.get("copy_overhead", zeros), resources, "copy overhead"),
                _integer(row.get("move_cost", 1), "migration cost", positive=True),
                host_list(row.get("allowed_hosts", list(host_indices)), "allowed hosts"),
                row.get("anti_affinity")))
        pools = []
        for row in _array(data.get("pools", []), "pools"):
            _fields(row, "pool", {"id", "hosts", "capacity"}, {"headroom"})
            pools.append(Pool(
                _identifier(row["id"], "pool ID"), host_list(row["hosts"], "pool hosts"),
                _vector(row["capacity"], resources, "pool capacity"),
                _vector(row.get("headroom", zeros), resources, "pool headroom")))
        if "links" in data:
            links = []
            for pair in _array(data["links"], "links"):
                if not isinstance(pair, list) or len(pair) != 2:
                    raise ValueError("a link needs two host IDs")
                indices = host_list(pair, "link")
                if len(indices) != 2:
                    raise ValueError("a link needs distinct host IDs")
                links.append(indices)
        else:
            links = [(i, j) for i in range(len(hosts)) for j in range(i + 1, len(hosts))]

        def placement(value, label):
            if not isinstance(value, dict) or set(value) != {work.id for work in workloads}:
                raise ValueError(f"{label} must assign every workload exactly once")
            if any(not isinstance(host, str) or host not in host_indices for host in value.values()):
                raise ValueError(f"{label} references an unknown host")
            return tuple(host_indices[value[work.id]] for work in workloads)

        return cls(data["name"], resources, tuple(hosts), tuple(workloads), tuple(pools),
                   tuple(sorted(links)), placement(data["start"], "start"), placement(data["goal"], "goal"))

    def to_dict(self):
        return {
            "schema_version": 1, "name": self.name, "resources": list(self.resources),
            "hosts": [{"id": h.id, "capacity": list(h.capacity), "headroom": list(h.headroom)}
                      for h in self.hosts],
            "workloads": [{"id": w.id, "demand": list(w.demand),
                           "copy_overhead": list(w.copy_overhead), "move_cost": w.move_cost,
                           "allowed_hosts": [self.hosts[h].id for h in sorted(w.allowed_hosts)],
                           "anti_affinity": w.anti_affinity} for w in self.workloads],
            "pools": [{"id": p.id, "hosts": [self.hosts[h].id for h in sorted(p.hosts)],
                       "capacity": list(p.capacity), "headroom": list(p.headroom)} for p in self.pools],
            "links": [[self.hosts[a].id, self.hosts[b].id] for a, b in sorted(self.links)],
            "start": state_ids(self, self.start), "goal": state_ids(self, self.goal),
        }

    def fingerprint(self):
        payload = json.dumps(self.to_dict(), sort_keys=True, separators=(",", ":"), ensure_ascii=True)
        return hashlib.sha256(payload.encode()).hexdigest()

    def with_goal(self, state):
        return replace(self, goal=tuple(state))


def load_instance(path) -> Instance:
    return Instance.from_dict(load_json(path))


def state_ids(instance: Instance, state: State) -> dict[str, str]:
    return {work.id: instance.hosts[host].id for work, host in zip(instance.workloads, state)}


def _state_shape(instance, state):
    return (isinstance(state, (tuple, list)) and len(state) == len(instance.workloads)
            and all(type(host) is int and 0 <= host < len(instance.hosts)
                    and host in instance.workloads[index].allowed_hosts for index, host in enumerate(state)))


def _affinity_valid(instance, occupancies):
    owners = {}
    for index, positions in enumerate(occupancies):
        group = instance.workloads[index].anti_affinity
        if group is None:
            continue
        for host in positions:
            key = (group, host)
            if key in owners and owners[key] != index:
                return False
            owners[key] = index
    return True


def stable_loads(instance: Instance, state: State) -> tuple[tuple[int, ...], ...]:
    if not _state_shape(instance, state):
        raise ValueError("invalid placement")
    loads = [[0] * len(instance.resources) for _ in instance.hosts]
    for index, host in enumerate(state):
        for resource, value in enumerate(instance.workloads[index].demand):
            loads[host][resource] += value
    return tuple(tuple(row) for row in loads)


def _required(instance, loads):
    requirement = Fraction(0)
    constraints = [(loads[h], host.capacity, host.headroom) for h, host in enumerate(instance.hosts)]
    constraints += [(tuple(sum(loads[h][r] for h in pool.hosts) for r in range(len(instance.resources))),
                     pool.capacity, pool.headroom) for pool in instance.pools]
    for demand, capacity, headroom in constraints:
        for value, limit, credit in zip(demand, capacity, headroom):
            deficit = value - limit
            if deficit > 0:
                if credit == 0:
                    return None
                requirement = max(requirement, Fraction(deficit, credit))
    return requirement


def state_level(instance: Instance, state: State) -> Fraction | None:
    if not _state_shape(instance, state):
        return None
    if not _affinity_valid(instance, [(host,) for host in state]):
        return None
    return _required(instance, stable_loads(instance, state))


def _changed(instance, source, destination):
    if not _state_shape(instance, source) or not _state_shape(instance, destination):
        return None
    changed = [i for i, (a, b) in enumerate(zip(source, destination)) if a != b]
    if len(changed) != 1:
        return None
    index = changed[0]
    a, b = source[index], destination[index]
    if (min(a, b), max(a, b)) not in instance.link_set:
        return None
    return index, a, b


def transition_loads(instance: Instance, source: State, destination: State):
    change = _changed(instance, source, destination)
    if change is None:
        raise ValueError("transition must move one bundle along an allowed link")
    index, a, b = change
    loads = [list(row) for row in stable_loads(instance, source)]
    work = instance.workloads[index]
    for r in range(len(instance.resources)):
        loads[a][r] += work.copy_overhead[r]
        loads[b][r] += work.demand[r] + work.copy_overhead[r]
    return tuple(tuple(row) for row in loads)


def transition_level(instance: Instance, source: State, destination: State) -> Fraction | None:
    change = _changed(instance, source, destination)
    if change is None:
        return None
    index, a, b = change
    occupancy = [(host,) if i != index else (a, b) for i, host in enumerate(source)]
    if not _affinity_valid(instance, occupancy):
        return None
    # The overlap allocation dominates both stable endpoints, including every pool.
    return _required(instance, transition_loads(instance, source, destination))


def legal_state(instance: Instance, state: State, level=Fraction(0)) -> bool:
    required = state_level(instance, state)
    return required is not None and required <= parse_level(level)


def candidate_neighbors(instance: Instance, state: State) -> Iterator[State]:
    if not _state_shape(instance, state):
        return
    for index, work in enumerate(instance.workloads):
        for destination in work.allowed_hosts:
            source = state[index]
            if source == destination or (min(source, destination), max(source, destination)) not in instance.link_set:
                continue
            yield tuple(destination if i == index else host for i, host in enumerate(state))


def migration_cost(instance: Instance, source: State, destination: State) -> int:
    change = _changed(instance, source, destination)
    if change is None:
        raise ValueError("invalid migration")
    return instance.workloads[change[0]].move_cost


def neighbors(instance: Instance, state: State, level=Fraction(0)):
    level = parse_level(level)
    for destination in candidate_neighbors(instance, state):
        required = transition_level(instance, state, destination)
        if required is not None and required <= level:
            yield destination, migration_cost(instance, state, destination)
