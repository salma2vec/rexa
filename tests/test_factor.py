from dataclasses import replace
from rexa.factor import factorize, factor_report
from rexa.model import Host, Workload, Instance, Pool
from rexa.compose import factored_plan, factored_headroom, factored_optimum
from rexa.exact import exact_reachable_optimum
from rexa.composition_benchmark import independent_islands, run_panel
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


def test_composed_threshold_is_maximum_not_sum_and_is_exact():
    instance = swaps(3)
    instance = replace(instance, hosts=tuple(replace(h, headroom=(3,)) if i < 2 else h
                                            for i, h in enumerate(instance.hosts)))
    result = factored_headroom(instance)
    assert result["level"] == "2"
    assert [e["certificate"]["level"] for e in result["certificate"]["factors"]] == ["2/3", "2", "2"]
    assert verify_composition(instance, result["certificate"])["valid"]
    bad = deepcopy(result["certificate"]); bad["level"] = "14/3"
    assert not verify_composition(instance, bad)["valid"]


def test_one_rigid_factor_blocks_every_headroom_level():
    instance = swaps(2)
    instance = replace(instance, hosts=tuple(replace(h, headroom=(0,)) if i < 2 else h
                                            for i, h in enumerate(instance.hosts)))
    result = factored_headroom(instance)
    assert result["status"] == "unreachable" and result["level"] is None
    assert verify_composition(instance, result["certificate"])["valid"]
    assert factored_headroom(swaps(3), max_states=1)["status"] == "unknown"


def test_factored_optimum_matches_flat_oracle_and_is_independently_verified():
    for n in (1, 2, 3):
        instance = swaps(n)
        result = factored_optimum(instance, 2)
        assert result["objective"] == exact_reachable_optimum(instance, 2)["objective"] == [n, n]
        assert result["enumerated_states"] == 4*n
        target = Instance.from_dict(result["instance"])
        assert verify_composition(target, result["certificate"])["valid"]
        bad = deepcopy(result["certificate"]); bad["objective"][0] -= 1
        assert not verify_composition(target, bad)["valid"]


def test_factored_drain_infeasibility_and_query_binding():
    instance = swaps(2)
    result = factored_optimum(instance, 0, drained_hosts=(0,))
    assert result["status"] == "infeasible"
    assert verify_composition(instance, result["certificate"])["valid"]
    bad = deepcopy(result["certificate"]); bad["drained_hosts"] = [2]
    assert not verify_composition(instance, bad)["valid"]
    assert factored_optimum(instance, 2, max_states=4)["status"] == "unknown"


def test_retained_panel_includes_scaling_benefit_and_coupling_failure(tmp_path):
    rows = run_panel(tmp_path)["cases"]
    assert len(rows) == 9
    independent = next(r for r in rows if r["case"] == "islands-12-independent")
    assert independent["candidate_states_product"] == 4**12
    assert independent["flat_status"] == "unknown"
    assert independent["factored_status"] == "optimal" and independent["factored_enumerated"] == 48
    coupled = next(r for r in rows if r["case"] == "islands-12-coupled")
    assert coupled["factor_count"] == 1 and coupled["factored_status"] == "unknown"
    assert (tmp_path / "summary.json").is_file()
