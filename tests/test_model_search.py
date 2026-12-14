"""Public examples and strict input boundaries used by CLI and proof consumers."""
from dataclasses import replace
from fractions import Fraction
from pathlib import Path

import pytest

from rexa.model import Instance, load_instance, load_json, parse_level, state_level, transition_level
from rexa.search import minimum_headroom, plan
from rexa.verify import verify

EXAMPLES = Path(__file__).parents[1] / "examples"


@pytest.mark.parametrize("name,baseline,threshold,cost", [
    ("fragmented_swap", "unreachable", "2", 2),
    ("rational_swap", "unreachable", "2/3", 2),
    ("spare_host", "found", "0", 3),
    ("vector_lock", "unreachable", "1", 2),
    ("copy_buffer", "unreachable", "1", 2),
    ("shared_pool", "unreachable", "2", 2),
    ("affinity_lock", "unreachable", None, None),
    ("consolidation_trap", "unreachable", "4", 4),
    ("consolidation_open", "found", "0", 4),
    ("optical_edge", "unreachable", "1", 24),
])
def test_examples_have_independently_checked_outcomes(name, baseline, threshold, cost):
    instance = load_instance(EXAMPLES / (name + ".json"))
    fixed = plan(instance, max_states=1000)
    result = minimum_headroom(instance, max_states=1000)
    assert fixed.status == baseline
    assert verify(instance, fixed.certificate).valid
    assert verify(instance, result.certificate).valid
    assert result.status == ("unreachable" if threshold is None else "found")
    assert result.level == (None if threshold is None else Fraction(threshold))
    assert result.cost == cost


def test_canonical_form_ignores_order_of_sets_but_binds_cost_and_goal():
    instance = load_instance(EXAMPLES / "shared_pool.json")
    permuted = replace(instance,
        workloads=tuple(replace(w, allowed_hosts=tuple(reversed(w.allowed_hosts))) for w in instance.workloads),
        pools=tuple(replace(p, hosts=tuple(reversed(p.hosts))) for p in instance.pools),
        links=tuple(reversed(instance.links)))
    assert instance.fingerprint() == permuted.fingerprint()
    assert Instance.from_dict(permuted.to_dict()).fingerprint() == instance.fingerprint()
    changed = replace(instance, workloads=(replace(instance.workloads[0], move_cost=2), *instance.workloads[1:]))
    assert changed.fingerprint() != instance.fingerprint()
    assert instance.with_goal(instance.start).fingerprint() != instance.fingerprint()


@pytest.mark.parametrize("value", [True, False, 0.5, -1, "-1/2", "NaN", "1e2", "1/0", " 1", "1 ", "", "1/2/3"])
def test_inexact_or_malformed_levels_are_rejected(value):
    with pytest.raises(ValueError):
        parse_level(value)


def test_exact_decimal_and_fraction_inputs_have_same_level():
    assert parse_level("0.125") == parse_level("1/8") == parse_level(Fraction(1, 8))


@pytest.mark.parametrize("mutation", [
    lambda d: d.update(schema_version=True),
    lambda d: d.update(unknown=0),
    lambda d: d["hosts"][0].update(capacity=[-1]),
    lambda d: d["hosts"][0].update(capacity=[1.0]),
    lambda d: d["workloads"][0].update(move_cost=False),
    lambda d: d["workloads"][0].update(allowed_hosts=[]),
    lambda d: d["workloads"][0].update(demand=[0]),
    lambda d: d["start"].update(w0="missing-host"),
    lambda d: d.update(links=[["h0", "h0"]]),
    lambda d: d["resources"].append("r0"),
])
def test_malformed_instance_rejected(mutation):
    data = load_json(EXAMPLES / "fragmented_swap.json")
    mutation(data)
    with pytest.raises(ValueError):
        Instance.from_dict(data)


def test_duplicate_json_keys_and_nonfinite_numbers_are_rejected(tmp_path):
    path = tmp_path / "bad.json"
    for text in ('{"schema_version":1,"schema_version":1}', '{"a":NaN}', '{"a":Infinity}'):
        path.write_text(text)
        with pytest.raises(ValueError):
            load_json(path)


def test_pool_counts_both_physical_copies_during_migration():
    instance = load_instance(EXAMPLES / "shared_pool.json")
    target = (1, 1)
    assert state_level(instance, instance.start) == state_level(instance, target) == 0
    assert transition_level(instance, instance.start, target) == 2
    assert transition_level(instance, target, instance.start) == 2


def test_stable_endpoints_alone_do_not_validate_copy_buffers():
    instance = load_instance(EXAMPLES / "copy_buffer.json")
    target = (1, 1)
    assert state_level(instance, target) == 0
    assert transition_level(instance, instance.start, target) == 1
