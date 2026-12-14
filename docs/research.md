# Research context and next questions

Rexa asks a concrete question: which resource-feasible workload placements can be reached through legal serial migrations, and what capacity increase in a declared family makes a fixed target reachable?

The implemented system combines an explicit reservation model, bounded exact search, rational minimum-headroom analysis, independent certificate checking, H0 component analysis, and an endpoint MILP with verified component-cut feedback. The MILP chooses layouts; graph search constructs routes. See [the model and proof arguments](model.md) for the exact contracts.

## Prior work that defines the boundary

| Primary source | Established work | Consequence for Rexa |
|---|---|---|
| [Kam, Kamali, Miller, Nishimura, Reconfiguration of Multisets with Applications to Bin Packing](https://arxiv.org/pdf/2405.05535) | Feasible single-item repacking, hardness results, restricted algorithms, and extra-resource questions. Its main model treats items of the same size and bins with the same contents as indistinguishable. | Reconfiguration and staging are established topics. Scalar, unlabeled results do not automatically apply to labeled, heterogeneous resource vectors and pools. |
| [Hermenier, Demassey, Lorca, Bin Repacking Scheduling in Virtualized Datacenters](https://fhermeni.github.io/pubs/hermenier-etal-cp2011.pdf) | Joint placement and transition scheduling with temporary resource use at source and destination; transition cycles can block a feasible final packing. | Endpoint feasibility is not a new proxy for migration feasibility. The distinction is explicit in earlier systems work. |
| [Dang and Hermenier, Continuous VM Placement Constraints](https://fhermeni.github.io/pubs/tu-etal-hotdep2013.pdf) | Placement policies that also constrain intermediate reconfiguration states. | Resident-copy anti-affinity is a declared model choice, not a claim that previous schedulers ignored transient policy. |
| [Kherbache, Hermenier, Madelaine, Scheduling Live Migration of Virtual Machines](https://www.btrplace.org/pubs/kherbache-tcc17.pdf) | Migration scheduling that accounts for memory activity, network topology, bandwidth, and parallelism. | Rexa's serial resource-envelope model answers a narrower question than an operational live-migration scheduler. |
| [Gupta, Guruganesh, Kumar, Wajc, Fully-Dynamic Bin Packing with Limited Repacking](https://arxiv.org/abs/1711.02078) | Tradeoffs between packing quality and movement costs under arrivals and departures. | Fixed-endpoint route costs and changed-bundle endpoint costs must be distinguished. Rexa provides no online competitive guarantee. |
| [Cheung, Gleixner, Steffy, Verifying Integer Programming Results](https://desteffy.github.io/papers/VerifyingIPResults.pdf) | Independent checking of exact integer-programming bounds and infeasibility through certificate inference rules. | Solver status and proof evidence are different interfaces. Exact arithmetic alone does not formally verify a checker implementation. |
| [Szeider, VIPR Certificate Construction from Black-Box ILP Solvers](https://drops.dagstuhl.de/storage/00lipics/lipics-vol379-cp2026/html/LIPIcs.CP.2026.52/LIPIcs.CP.2026.52.html) | Converts numerical solver-oracle answers into independently checkable rational certificates. | General MILP proof generation has existing infrastructure; Rexa currently checks domain-specific graph evidence instead. |
| [Edelsbrunner, Letscher, Zomorodian, Topological Persistence and Simplification](https://doi.org/10.1007/s00454-002-2885-2) | The filtration/persistence framework for following topological changes across a growing complex. | H0 births and merges are a standard tool applied to Rexa's capacity-activated configuration graph. |

The engineering focus is the composition: a small shared input schema, independently recomputed transfer constraints, exact threshold witnesses and lower cuts, and checked feedback from graph closure into an existing numerical optimizer. The implementation and these derivations do not establish publication-level novelty. Staging, repacking, persistent components, and independent optimization certificates each have prior art.

### Complete-component tradeoff

Once the complete reachable component has been enumerated, the exact endpoint objective can also be minimized directly over that finite set, after applying endpoint drain constraints. This avoids repeatedly solving the MILP and revisiting the same component. The current feedback loop is a research interface for independently checked exclusions; it has no demonstrated runtime advantage over direct component minimization.

An arbitrary closed-set certificate may contain unreachable states, so minimizing over that superset alone would not establish a reachable optimum. The direct baseline needs the actual reachable component or additional reachability witnesses. Any future speedup claim should compare both approaches on matched instances, including enumeration, solver, and verification costs.

## What the current evidence establishes

The tests include independent tiny-state enumeration, fixed-level path/cost comparisons, exact rational thresholds, rigid obstructions, malformed-certificate mutations, and forged numerical solver output. MILP tests distinguish a static two-host optimum from the reachable three-host start when a shared pool blocks every transient copy. They also check that a closed-component inequality preserves all states in an independently enumerated reachable set.

These are correctness experiments for the declared synthetic model. Search limits and numerical outcomes remain visible: `unknown` cannot become an unreachability proof, and an accepted path does not independently certify endpoint or route optimality. The checker is separately implemented and tested; it has not been formally verified in a theorem prover.

## Research priorities

### 1. Compress proofs and decompose the state space

Explicit closed sets can be exponentially large. The immediate research problem is to replace enumeration with smaller evidence while preserving independently checkable closure. Candidates include decision diagrams, resource-separator decompositions, local invariants, and certified symmetry quotients.

Each proposal needs a sound lifting/composition rule. Equal demand vectors alone do not justify merging labeled bundles with different goals, costs, eligibility, or affinity. A compressed component must still account for every legal boundary successor. Compare certificate bytes and verification work as well as search time; moving the exponential work into the checker is not a scalability result. These representations are not implemented.

### 2. Separate headroom from route cost

The current bottleneck search minimizes one scalar headroom level and returns a feasible route. It does not solve a Pareto problem. A next step is to retain nondominated `(headroom, route cost)` labels, or run independently bounded cost queries at certified thresholds.

A multidimensional augmentation frontier also needs explicit axes, bounds, and an ordering. CPU, memory, pool capacity, and added hosts are different interventions. Define a certificate for each claimed frontier point and for the excluded dominated region before advertising a Pareto guarantee. This is proposed work.

### 3. Extend solver evidence through existing proof formats

The endpoint layer already checks integer assignments and closed-component Hamming inequalities. A later adapter could add exact bound or infeasibility certificates using established VIPR tooling. That would be a separate capability from feasible-path replay. Benchmark against the current domain-specific cuts before considering a general-purpose proof-producing MILP implementation.

### 4. Validate richer transition semantics

Parallel migration, directional links, bandwidth, changing demand, replica quorum, and failure recovery require additional state and proof rules. Each extension should first get an independently implemented checker and small counterexamples. Public workload traces can inform demand distributions, but they do not supply valid target layouts, migration permissions, or guaranteed overhead envelopes automatically.

## Evaluation standard

Retain every seed, status, budget, and negative case. Compare direct-to-goal greedy moves, endpoint-only optimization, exact planning, and component-cut optimization under the same instance contract. Report search expansions, certificate size, checker work/time, and solver time separately. A greedy dead end says that heuristic is stuck; a static optimizer is evaluated on the endpoint problem it was actually given.

The repository contains original code and synthetic fixtures. Claims about production throughput, Microsoft infrastructure, or physical control-system safety require separate data, implementation, and validation.
