"""Independent partition and composition checks; no decomposition imports."""
from __future__ import annotations

from dataclasses import replace
from .model import Instance, Pool, parse_level
from .verify import verify


def _indices(value, bound, label):
    if (type(value) is not list or not value or
        any(type(i) is not int or not 0 <= i < bound for i in value) or
        value != sorted(set(value))):
        raise ValueError(f"{label} must be sorted distinct valid indices")
    return value


def checked_partition(instance, entries):
    """Rebuild every projected constraint and verify resource independence."""
    if type(entries) is not list or not entries or len(entries) > len(instance.workloads):
        raise ValueError("invalid factor count")
    seen_workloads, seen_hosts, seen_pools, locals_ = set(), set(), set(), []
    for entry in entries:
        if type(entry) is not dict or set(entry) != {"workloads", "hosts", "pools", "instance", "certificate"}:
            raise ValueError("invalid factor fields")
        wi = _indices(entry["workloads"], len(instance.workloads), "workloads")
        hi = _indices(entry["hosts"], len(instance.hosts), "hosts")
        pi = entry["pools"]
        if type(pi) is not list:
            raise ValueError("pool indices must be an array")
        if pi:
            _indices(pi, len(instance.pools), "pools")
        if seen_workloads.intersection(wi) or seen_hosts.intersection(hi) or seen_pools.intersection(pi):
            raise ValueError("factors share workloads, eligible hosts or a resource pool")
        seen_workloads.update(wi); seen_hosts.update(hi); seen_pools.update(pi)
        eligible = set(h for w in wi for h in instance.workloads[w].allowed_hosts)
        if set(hi) != eligible:
            raise ValueError("factor hosts differ from the eligible-host union")
        required_pools = {p for p, pool in enumerate(instance.pools) if set(pool.hosts).intersection(hi)}
        if set(pi) != required_pools:
            raise ValueError("a resource pool has been omitted or invented")
        local = Instance.from_dict(entry["instance"])
        mapping = {h: i for i, h in enumerate(hi)}
        expected = Instance(local.name, instance.resources,
            tuple(instance.hosts[h] for h in hi),
            tuple(replace(instance.workloads[w],
                allowed_hosts=tuple(mapping[h] for h in instance.workloads[w].allowed_hosts)) for w in wi),
            tuple(Pool(instance.pools[p].id,
                tuple(mapping[h] for h in instance.pools[p].hosts if h in mapping),
                instance.pools[p].capacity, instance.pools[p].headroom) for p in pi),
            tuple((mapping[a], mapping[b]) for a, b in instance.links if a in mapping and b in mapping),
            tuple(mapping[instance.start[w]] for w in wi),
            tuple(mapping[instance.goal[w]] for w in wi))
        if local.fingerprint() != expected.fingerprint():
            raise ValueError("local instance does not equal its declared projection")
        locals_.append(local)
    if seen_workloads != set(range(len(instance.workloads))):
        raise ValueError("partition omits a workload")
    return locals_


def verify_composition(instance, certificate, *, max_states=200000):
    """Verify local proofs under one aggregate state-entry budget."""
    try:
        if type(max_states) is not int or max_states <= 0:
            raise ValueError("max_states must be a positive integer")
        instance = replace(instance)
        Instance.from_dict(instance.to_dict())
        if type(certificate) is not dict:
            raise ValueError("composition must be an object")
        kind = certificate.get("kind")
        fields = {"schema_version", "kind", "instance_sha256", "level", "factors"}
        if kind in ("factored_optimum", "factored_infeasible"):
            fields.add("drained_hosts")
        if kind == "factored_optimum":
            fields.add("objective")
        if set(certificate) != fields:
            raise ValueError("invalid composition fields")
        if type(certificate["schema_version"]) is not int or certificate["schema_version"] != 1:
            raise ValueError("unsupported composition schema")
        if certificate["instance_sha256"] != instance.fingerprint():
            raise ValueError("composition instance fingerprint differs")
        kind = certificate["kind"]
        expected_kind = {"factored_path": "path", "factored_obstruction": "closed_component",
                         "factored_minimum": "minimum_headroom",
                         "factored_headroom_obstruction": "headroom_unreachable",
                         "factored_optimum": "reachable_optimum",
                         "factored_infeasible": "reachable_infeasible"}
        if kind not in expected_kind:
            raise ValueError("unsupported composition kind")
        infinite = kind == "factored_headroom_obstruction"
        if infinite and certificate["level"] is not None:
            raise ValueError("headroom obstruction cannot claim a finite threshold")
        level = None if infinite else parse_level(certificate["level"])
        locals_ = checked_partition(instance, certificate["factors"])
        drains = certificate.get("drained_hosts", [])
        if type(drains) is not list or (drains and _indices(drains, len(instance.hosts), "drained_hosts") != drains):
            raise ValueError("invalid drained host list")
        count, costs, obstructions, thresholds = 0, 0, 0, []
        objectives = [0, 0]
        for local, entry in zip(locals_, certificate["factors"]):
            proof = entry["certificate"]
            if proof is None and kind in ("factored_obstruction", "factored_headroom_obstruction", "factored_infeasible"):
                continue
            if type(proof) is not dict:
                raise ValueError("missing local proof")
            fields = ("path", "states", "lower_component")
            if any(type(proof[key]) is not list for key in fields if key in proof):
                raise ValueError("malformed local state array")
            count += sum(len(proof[key]) for key in fields if key in proof)
            if count > max_states:
                raise ValueError("aggregate proof exceeds max_states")
            expected = expected_kind[kind]
            if proof.get("kind") != expected:
                raise ValueError("local proof kind or level differs")
            if not infinite:
                local_level = parse_level(proof.get("level"))
                if kind == "factored_minimum":
                    thresholds.append(local_level)
                elif local_level != level:
                    raise ValueError("local proof level differs")
            report = verify(local, proof, max_states=max_states)
            if not report.valid:
                raise ValueError("local proof rejected: " + report.message)
            if kind in ("factored_optimum", "factored_infeasible"):
                projected = [i for i, h in enumerate(entry["hosts"]) if h in drains]
                if proof["drained_hosts"] != projected:
                    raise ValueError("local drain constraint differs from the global query")
            if kind == "factored_optimum":
                objectives = [a + b for a, b in zip(objectives, proof["objective"])]
            costs += report.cost or 0
            obstructions += expected in ("closed_component", "headroom_unreachable", "reachable_infeasible")
        if kind in ("factored_obstruction", "factored_headroom_obstruction", "factored_infeasible") and not obstructions:
            raise ValueError("no local obstruction was supplied")
        if kind == "factored_minimum" and max(thresholds) != level:
            raise ValueError("global threshold differs from the maximum verified local minimum")
        if kind == "factored_optimum":
            claimed = certificate["objective"]
            if (type(claimed) is not list or any(type(v) is not int for v in claimed) or claimed != objectives):
                raise ValueError("global objective differs from the sum of verified local objectives")
        return {"valid": True, "kind": kind, "level": None if level is None else str(level),
                "checked_states": count, "cost": None if obstructions else costs}
    except (ValueError, TypeError, KeyError, IndexError, AttributeError, OverflowError) as error:
        return {"valid": False, "message": str(error)}
