# Retained experiments

The current panel contains **23 synthetic cases**: ten fixed counterexamples / controls, twelve consecutive random seeds (0 through 11), and an intentional state-budget limit. Every input, outcome, certificate, timing and source hash is retained.

## Reproduce

```bash
python -m pip install -e '.[dev]'
rexa bench --examples examples --output benchmarks/new-run --seeds 12 --max-states 5000 --timeout 10
```

The output directory must be new or empty. [Protocol](reference-v2/protocol.json) / [complete JSON](reference-v2/summary.json) / [CSV](reference-v2/summary.csv).

## Results

| Query | Observed outcome |
|---|---|
| Fixed target at zero headroom | 2 paths, 20 certified unreachable targets, 1 unknown |
| Minimum declared headroom | 15 exact finite thresholds, 7 certified finite-headroom obstructions, 1 unknown |
| Static MILP endpoint + route check | 8 proposed endpoints certified unreachable |
| Checked-cut endpoint optimization | 23 accepted paths; 23 checked cuts across 8 cases |
| Useful consolidation control | 3 active hosts reduced to 2 in one migration; cost 4 |
| Spare-host detour | Direct-goal greedy blocked; exact planner found a three-move route |

**The endpoint optimizer answers a different question from fixed-target search.** It may keep the current layout. Twenty-two of its accepted paths are zero-move results; only the positive consolidation control frees a host. The all-found count is not a 23-case consolidation success claim.

All emitted certificates passed independent checking. The budget control has no certificate for either unresolved fixed-target query. `checked_hosts` is populated only after accepting a linked path; unchecked numerical layouts stay in `candidate_hosts`.

| Case | Fixed target | Minimum level | Static hosts / route | Checked hosts | Cuts |
|---|---|---:|---|---:|---:|
| [affinity_lock](reference-v2/case-000/summary.json) | unreachable | no finite level | 2 / found | 2 | 0 |
| [consolidation_open](reference-v2/case-001/summary.json) | found | 0 | 2 / found | 2 | 0 |
| [consolidation_trap](reference-v2/case-002/summary.json) | unreachable | 4 | 2 / unreachable | 3 | 9 |
| [copy_buffer](reference-v2/case-003/summary.json) | unreachable | 1 | 1 / unreachable | 2 | 2 |
| [fragmented_swap](reference-v2/case-004/summary.json) | unreachable | 2 | 2 / found | 2 | 0 |
| [synthetic_optical_edge](reference-v2/case-005/summary.json) | unreachable | 1 | 2 / found | 2 | 0 |
| [rational_swap](reference-v2/case-006/summary.json) | unreachable | 2/3 | 2 / found | 2 | 0 |
| [shared_pool](reference-v2/case-007/summary.json) | unreachable | 2 | 1 / unreachable | 2 | 2 |
| [spare_host](reference-v2/case-008/summary.json) | found | 0 | 2 / found | 2 | 0 |
| [vector_lock](reference-v2/case-009/summary.json) | unreachable | 1 | 2 / found | 2 | 0 |
| [seed-000](reference-v2/case-010/summary.json) | unreachable | 8 | 1 / unreachable | 3 | 1 |
| [seed-001](reference-v2/case-011/summary.json) | unreachable | no finite level | 2 / unreachable | 3 | 4 |
| [seed-002](reference-v2/case-012/summary.json) | unreachable | no finite level | 2 / found | 2 | 0 |
| [seed-003](reference-v2/case-013/summary.json) | unreachable | 7 | 2 / found | 2 | 0 |
| [seed-004](reference-v2/case-014/summary.json) | unreachable | 5/2 | 2 / unreachable | 3 | 2 |
| [seed-005](reference-v2/case-015/summary.json) | unreachable | 7/2 | 2 / found | 2 | 0 |
| [seed-006](reference-v2/case-016/summary.json) | unreachable | no finite level | 2 / found | 2 | 0 |
| [seed-007](reference-v2/case-017/summary.json) | unreachable | 2 | 3 / found | 3 | 0 |
| [seed-008](reference-v2/case-018/summary.json) | unreachable | no finite level | 2 / found | 2 | 0 |
| [seed-009](reference-v2/case-019/summary.json) | unreachable | no finite level | 2 / unreachable | 3 | 1 |
| [seed-010](reference-v2/case-020/summary.json) | unreachable | 4 | 2 / unreachable | 3 | 2 |
| [seed-011](reference-v2/case-021/summary.json) | unreachable | no finite level | 2 / found | 2 | 0 |
| [budget-limit](reference-v2/case-022/summary.json) | unknown | unknown | 1 / found | 1 | 0 |

## What changed between the panels

The [initial 22-case panel](reference/summary.json) exercised obstructions but produced no nonempty optimizer path. The matched `consolidation_open` control adds four pool units to `consolidation_trap`, leaving demands, hosts and endpoints unchanged. It demonstrates the productive migration as well as the blocked case. All original cases remain in the current panel.

The second panel also adds explicit consistency checks between proof evidence and displayed result metadata. The first panel's [exact source snapshot](reference/source/rexa/) is retained alongside its hashes; its emitted proofs were independently checked.

## Measurement scope

Recorded environment: Python 3.12.16 / NumPy 2.3.5 / SciPy 1.17.0, x86-64 Linux. Random endpoints are made stable-feasible by construction; low transient slack deliberately stresses migration. These are small conditioned problems, not representative cloud traces.

Search timing excludes independent checking. Integrated optimization includes its internal checks; its separate boundary-check timing is also retained. Static endpoint optimization and route search receive separate time budgets. These timers are not matched end-to-end performance comparisons.

This panel tests model behavior and evidence integrity. It establishes no production-scale throughput or speedup over existing repacking schedulers. The complete-component minimization baseline and larger-trace evaluation are described in the [research plan](../docs/research.md).
