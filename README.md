# Rexa

Workload placement with a checked migration path and an exact answer to how much spare capacity it needs.

Rexa combines a HiGHS endpoint MILP with graph search over legal placements. The model accounts for CPU / memory vectors, copy buffers, shared pools, host eligibility and anti-affinity. A separate checker recomputes every resource reservation using exact arithmetic.

A compact final packing can still be unreachable. Rexa returns either a checked path, a closed-component certificate explaining that obstruction, or `unknown` when a budget runs out. Checked component bounds feed back into the MILP so it can choose a reachable endpoint.

## Run

Python 3.11+:

```bash
python -m pip install -e '.[dev]'
rexa headroom examples/rational_swap.json --output proof.json
rexa verify proof.json --expected-instance examples/rational_swap.json
rexa topology examples/rational_swap.json --certificate proof.json --html explorer.html
python -m pytest -q
```

In the swap example, two workloads each need six units on ten-unit hosts. Neither can move first. Rexa certifies an exact threshold of **2/3**, where each host gains three units per level: two extra units per host make the swap possible.

The [interactive example](examples/preview.html) shows placement components merging as capacity increases, plus before / copy / after loads for each move.

## Checked decomposition

Independent resource groups can be solved separately. The checker verifies the partition, every local proof and the composed threshold or endpoint objective. In the retained 12-group synthetic case, the optimizer enumerates **48 local states** against **16,777,216 global candidate placements**. A shared-pool control prevents decomposition and remains unresolved under the same budget.

```bash
rexa compose headroom examples/rational_swap.json --output composed.json --html factors.html
rexa verify composed.json
rexa compose optimize examples/consolidation_open.json --output optimum.json
python -m rexa.composition_benchmark --output local-runs/composition
```

[Composition contract + evidence](docs/composition.md) / [all original experiments](benchmarks/README.md).

Scope: bounded exact research software for serial migrations. Components and proofs can grow exponentially; the checker validates the stated model. HiGHS optimality reports remain numerical. All shipped workloads are synthetic.

[Model + certificate semantics](docs/model.md) / [research program](docs/research.md) / [examples](examples/README.md) / [MIT license](LICENSE).
