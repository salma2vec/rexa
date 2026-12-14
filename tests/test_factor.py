from dataclasses import replace
from rexa.factor import factorize, factor_report
from rexa.model import Host, Workload, Instance, Pool
from rexa.compose import factored_plan
from rexa.compose_verify import verify_composition
from copy import deepcopy


def swaps(n=2):
    return Instance("independent-swaps", ("memory",),
        tuple(Host(f"h{i}", (10,), (1,)) for i in range(2*n)),
        tuple(Workload(f"w{i}", (6,), (0,), 1, (2*(i//2), 2*(i//2)+1), None)
              for i in range(2*n)), (), tuple((2*i, 2*i+1) for i in range(n)),
        tuple(range(2*n)), tuple(i ^ 1 for i in range(2*n)))


def test_disjoint_islands_preserve_all_local_constraints():
    instance = swaps(3)
    factors = factorize(instance)
    assert len(factors) == 3
    assert all(f.instance.start == (0, 1) and f.instance.goal == (1, 0) for f in factors)
    assert all(f.instance.links == ((0, 1),) for f in factors)
    assert factor_report(instance)["candidate_states_product"] == 64
    assert factor_report(instance)["candidate_states_sum"] == 12


def test_shared_pool_couples_otherwise_disjoint_workloads_even_with_spare_capacity():
    instance = swaps(3)
    pool = Pool("shared", (0, 2), (100,), (0,))
    factors = factorize(replace(instance, pools=(pool,)))
    assert [len(f.workloads) for f in factors] == [4, 2]
    assert factors[0].pools == (0,)


def test_unused_pool_hosts_are_eliminated_but_resource_limit_is_preserved():
    instance = swaps(1)
    instance = replace(instance, hosts=instance.hosts + (Host("empty", (50,), (0,)),),
        pools=(Pool("shared", (0, 2), (20,), (1,)),))
    factor = factorize(instance)[0]
    assert factor.hosts == (0, 1)
    assert factor.instance.pools == (Pool("shared", (0,), (20,), (1,)),)


def test_composed_paths_and_obstructions_are_independently_checked():
    instance = swaps(3)
    for level, status in [(0, "unreachable"), (2, "found")]:
        result = factored_plan(instance, level)
        assert result["status"] == status
        assert verify_composition(instance, result["certificate"])["valid"]
    assert result["path"][-1] == list(instance.goal)
    assert len(result["path"]) == 7
    assert not verify_composition(instance, result["certificate"], max_states=4)["valid"]


def test_composition_rejects_omissions_and_modified_local_constraints():
    instance = swaps(2)
    cert = factored_plan(instance, 2)["certificate"]
    for mutate in [lambda c: c["factors"].pop(),
                   lambda c: c["factors"][0]["instance"]["hosts"][0].update(capacity=[999]),
                   lambda c: c["factors"][1].update(hosts=[0, 1]),
                   lambda c: c.update(level="1")]:
        changed = deepcopy(cert); mutate(changed)
        assert not verify_composition(instance, changed)["valid"]
