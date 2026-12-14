"""Cross-check composition against flat searches and the atomic path checker."""
from copy import deepcopy
from dataclasses import replace
from fractions import Fraction
import random
import pytest
from rexa.compose import factored_headroom, factored_optimum
from rexa.compose_verify import verify_composition
from rexa.composition_benchmark import independent_islands
from rexa.exact import exact_reachable_optimum
from rexa.model import Instance, Pool, migration_cost
from rexa.search import minimum_headroom
from rexa.verify import verify


@pytest.mark.parametrize("seed", range(24))
def test_vector_overhead_cost_and_affinity_composition_against_flat_oracle(seed):
    rng = random.Random(seed)
    instance = independent_islands(2)
    hosts = tuple(replace(h, capacity=(h.capacity[0], 12), headroom=(rng.randint(1, 3), 2))
                  for h in instance.hosts)
    work = tuple(replace(w, demand=(w.demand[0], rng.randint(1, 5)),
                        copy_overhead=(rng.randint(0, 2), 1), move_cost=rng.randint(1, 7))
                 for w in instance.workloads)
    instance = replace(instance, resources=("memory", "cpu"), hosts=hosts, workloads=work)
    composed = factored_headroom(instance)
    flat = minimum_headroom(instance)
    assert composed["level"] == str(flat.level)
    assert verify_composition(instance, composed["certificate"])["valid"]
    route = [tuple(s) for s in composed["path"]]
    atomic = {"schema_version": 1, "kind": "path", "instance_sha256": instance.fingerprint(),
              "level": composed["level"], "path": composed["path"],
              "cost": sum(migration_cost(instance, a, b) for a, b in zip(route, route[1:]))}
    assert verify(instance, atomic).valid
    optimum = factored_optimum(instance, flat.level)
    assert optimum["objective"] == exact_reachable_optimum(instance, flat.level)["objective"]
    assert verify_composition(Instance.from_dict(optimum["instance"]), optimum["certificate"])["valid"]


def test_a_cross_factor_pool_cannot_be_hidden_by_rebinding_the_fingerprint():
    instance = independent_islands(2)
    proof = factored_headroom(instance)["certificate"]
    coupled = replace(instance, pools=(Pool("global", (0, 1, 2, 3), (18,), (1,)),))
    forged = deepcopy(proof); forged["instance_sha256"] = coupled.fingerprint()
    assert not verify_composition(coupled, forged)["valid"]
