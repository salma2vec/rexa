# Checked resource decomposition

The new path is explicit: discover independent resource factors; solve each factor; check its proof; check that every global constraint belongs to one factor. The checker imports the schema and atomic checker, never the planner's factorization routine.

## Conditions and proof

Each workload belongs to one factor. Its entire eligible-host set belongs to that factor. Eligible hosts are disjoint across factors. Any pool touching eligible hosts in multiple factors merges them, even if the pool currently has spare capacity. Pools that touch unused hosts retain their full capacity constraint; unused hosts contribute zero load. Host-local anti-affinity and copy overhead stay within a factor. A legal move therefore changes one factor and leaves all other constraints unchanged.

Under these conditions the fixed-level configuration graph is the Cartesian product of the local graphs. A serial concatenation of local witness paths is a global witness. One verified local closed cut blocks the global target. If each local minimum threshold is alpha_i in the same scalar headroom family, the global minimum is max(alpha_i): every route projects to local routes, and local witnesses compose at that maximum.

Active-host count is additive because eligible host sets are disjoint. Net moved-workload cost is also additive. Exact local lexicographic minima therefore compose to an exact global endpoint minimum. The returned migration route has a checked cost; this does not establish minimum route cost.

An atomic optimum proof contains a closed set containing the start, a feasible path to the selected endpoint, and its objective. Closure contains every reachable state. Checking that the witness minimizes over that closed superset proves reachable optimality even if the certificate includes unreachable states. Drain infeasibility requires that every state in the closed set violates the endpoint drain constraint.

## Reproduce

```bash
python -m rexa.composition_benchmark --output local-runs/composition
rexa compose headroom examples/rational_swap.json --output composed.json --html factors.html
rexa verify composed.json --expected-instance examples/rational_swap.json
rexa compose optimize examples/consolidation_open.json --output optimum.json
rexa verify optimum.json
```

The retained nine-case panel includes 1 / 2 / 3 / 6 / 10 / 12 independent islands and 2 / 6 / 12 coupled controls. With a state budget of 128, the 12-island optimum enumerates 48 local states; its global candidate product has 16,777,216 placements. The flat search remains unknown. A shared pool forces all islands into one factor; the six- and twelve-island controls remain unknown. These are exact state-count comparisons on synthetic instances, not production throughput measurements. See [all outcomes](../benchmarks/composition/summary.json).

Plan/headroom queries bound cumulative local expansions and each local discovered set using the remaining budget. Endpoint queries charge every local discovered state. Proof verification separately bounds the sum of all witness and closed-set state entries. No budget expiry is treated as infeasibility.

## Research context

[Kam et al., Algorithmica 2025](https://doi.org/10.1007/s00453-025-01324-w) study feasible repacking, extra resources and restricted reconfiguration algorithms. Independent decomposition and graph products are established techniques. Rexa's implementation applies a conservative incidence rule to labeled resource vectors, transient copies and shared pools; it does not claim a new decomposition theorem.

[Szeider, CP 2026](https://drops.dagstuhl.de/entities/document/10.4230/LIPIcs.CP.2026.52) constructs independently checkable VIPR certificates from solver oracles. Rexa's new optimum proof uses closed graph sets and a reachable witness; it is not a VIPR implementation or a general MILP proof format.

The next hard case is a small shared separator between otherwise independent groups. The current rule merges such groups. A useful extension needs a checked interface-state abstraction and evidence that it reduces both search and proof work. Arbitrary concurrency, changing demand and directional migration remain outside the model.
