"""Conservative resource-incidence decomposition of placement state spaces."""
from __future__ import annotations

from dataclasses import dataclass, replace
from math import prod

from .model import Instance, Pool


@dataclass(frozen=True)
class Factor:
    workloads: tuple[int, ...]
    hosts: tuple[int, ...]
    pools: tuple[int, ...]
    instance: Instance

    def to_dict(self):
        return {"workloads": list(self.workloads), "hosts": list(self.hosts),
                "pools": list(self.pools), "instance": self.instance.to_dict()}


def factorize(instance: Instance) -> tuple[Factor, ...]:
    """Separate only disjoint eligible-host sets with no shared resource pool.

    A pool couples every workload that could ever use one of its hosts, even
    if the initial placement has spare capacity. Coupled factors are merged.
    This intentionally declines some finer decompositions that might be safe.
    """
    parent = list(range(len(instance.workloads)))

    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def join(indices):
        if indices:
            first = root(indices[0])
            for i in indices[1:]:
                parent[root(i)] = first

    eligible = [set(w.allowed_hosts) for w in instance.workloads]
    for host in range(len(instance.hosts)):
        join([i for i, allowed in enumerate(eligible) if host in allowed])
    for pool in instance.pools:
        join([i for i, allowed in enumerate(eligible) if allowed.intersection(pool.hosts)])
    groups = {}
    for i in range(len(parent)):
        groups.setdefault(root(i), []).append(i)
    factors = []
    for group in sorted(groups.values(), key=lambda g: g[0]):
        workloads = tuple(group)
        hosts = tuple(sorted(set().union(*(eligible[i] for i in workloads))))
        host_index = {old: new for new, old in enumerate(hosts)}
        pools = tuple(i for i, pool in enumerate(instance.pools) if set(pool.hosts).intersection(hosts))
        local = Instance(
            name=f"factor-{group[0]}", resources=instance.resources,
            hosts=tuple(instance.hosts[h] for h in hosts),
            workloads=tuple(replace(instance.workloads[i],
                allowed_hosts=tuple(host_index[h] for h in instance.workloads[i].allowed_hosts))
                for i in workloads),
            pools=tuple(Pool(instance.pools[p].id,
                tuple(host_index[h] for h in instance.pools[p].hosts if h in host_index),
                instance.pools[p].capacity, instance.pools[p].headroom) for p in pools),
            links=tuple((host_index[a], host_index[b]) for a, b in instance.links
                        if a in host_index and b in host_index),
            start=tuple(host_index[instance.start[i]] for i in workloads),
            goal=tuple(host_index[instance.goal[i]] for i in workloads))
        factors.append(Factor(workloads, hosts, pools, local))
    return tuple(factors)


def factor_report(instance: Instance):
    factors = factorize(instance)
    counts = [prod(len(w.allowed_hosts) for w in f.instance.workloads) for f in factors]
    return {"factor_count": len(factors), "candidate_states_product": prod(counts),
            "candidate_states_sum": sum(counts), "factor_candidate_states": counts,
            "scope": "candidate placements before feasibility; these are not reachable-state counts"}
