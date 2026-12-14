# Rexa implementation contract

**Rexa** analyzes reconfiguration of heterogeneous, multi-resource workload placements. The first release is an exact bounded research engine and a domain-specific layer over HiGHS, with an independent checker. It is not a replacement implementation of a general MILP solver.

## Mathematical model

A stable state is a tuple of host indices, one per labeled workload bundle. Bundles are indivisible; callers can aggregate shards that must move together. Resources use nonnegative integer units. Host capacities and optional shared resource pools constrain summed demand. Workloads have permitted hosts, a positive integer migration cost, nonnegative copy overhead, and an optional anti-affinity group. Distinct bundles in one anti-affinity group may not occupy the same host, including during migration. The migration network is an undirected graph, complete by default.

One serial migration changes one bundle's host. Both source and destination reserve its demand plus copy overhead during transfer. Other bundles remain unchanged. The source is released after cutover. This symmetric transfer model makes every legal edge reversible; it does not model parallel migration, preemption, live bandwidth, dirty-page convergence, replica quorum, or timing deadlines.

A nonnegative rational scalar `level` expands each host/pool capacity by `level * headroom_vector`. Zero coefficients stay rigid. For a state or transition, its exact activation level is the maximum of all positive resource deficits divided by positive headroom coefficients. A violated rigid constraint, forbidden host/link, or anti-affinity conflict gives activation `None` (no finite level). A transition activation includes source, peak and destination checks.

At level a, legal placements and legal single-bundle moves form an undirected graph G(a). Increasing a adds vertices and edges. Reachability between fixed valid endpoints is monotone; the total component count need not be monotone because new vertices can appear. The topology module computes H0 component births/merges with union-find. It does not claim higher-dimensional topology or formal physical-system safety.

## Python API / model.py

`State = tuple[int, ...]`.

Frozen dataclasses:

* `Host(id: str, capacity: tuple[int,...], headroom: tuple[int,...])`
* `Workload(id: str, demand: tuple[int,...], copy_overhead: tuple[int,...], move_cost: int, allowed_hosts: tuple[int,...], anti_affinity: str | None)`
* `Pool(id: str, hosts: tuple[int,...], capacity: tuple[int,...], headroom: tuple[int,...])`
* `Instance(name: str, resources: tuple[str,...], hosts: tuple[Host,...], workloads: tuple[Workload,...], pools: tuple[Pool,...], links: tuple[tuple[int,int],...], start: State, goal: State)`

`Instance.from_dict(payload)` strictly validates JSON. `Instance.to_dict()` emits canonical schema-v1 JSON using external IDs. `Instance.fingerprint()` hashes canonical JSON. `Instance.with_goal(state)` returns a replaced instance. `load_instance(path)` reads duplicate-key-safe JSON. `parse_level(value)` accepts canonical nonnegative rational strings or nonnegative integers, rejects floats/bools. `state_ids(instance,state)` returns an ID mapping.

Planner-side helpers: `state_level(instance,state) -> Fraction | None`; `transition_level(instance,source,destination) -> Fraction | None`; `candidate_neighbors(instance,state)` yields single-change states allowed by hosts/network (capacity may fail); `neighbors(instance,state,level)` yields `(destination, move_cost)` after checking transition activation; `migration_cost(instance,source,destination)`; `legal_state(instance,state,level)`.

The checker must not import planner-side feasibility/transition/search functions. It can import immutable dataclasses, parsing, canonical fingerprint, and Fraction; it recomputes capacity, overlap, affinity, allowed-host and link constraints independently.

## Certificates / verify.py

All certificates have `schema_version: 1`, `kind`, `instance_sha256`; reject unrecognized fields. States are lists of integer indices. Resource claims are recomputed, never trusted. Reject mismatched hashes, malformed/truncated state vectors, duplicate component states, booleans as integers, nonfinite/floating levels and oversized certificates. Result API: `verify(instance, certificate, max_states=200000) -> VerificationResult`; result exposes `valid`, `kind`, `message`, `checked_states`, `checked_edges`, `cost`, `level`, and `to_dict()`.

Kinds:

1. `path`: fields `level` (rational string), `path` (states including start and goal), `cost` (sum of migration costs). Check initial/final equality, every stable state and every transfer peak. This certifies feasible execution under the declared model; it does not certify shortest cost.
2. `closed_component`: fields `level`, `states`. The set contains start, excludes goal, contains valid states, and is closed under EVERY legal successor at the declared level. It need not be minimal or prove each listed state reachable. Closure proves the target is unreachable. Budget exhaustion must never produce this certificate.
3. `minimum_headroom`: fields `level`, `path`, `cost`, `lower_component`. Endpoints must be valid at level0. Path is valid at level a*. For a*>0 the component contains start, excludes goal, all vertices have activation <a*, and it is closed under every edge with activation <a*. For a*=0 the lower component must be empty; nonnegativity supplies the lower bound. A valid path plus a strict-sublevel cut certifies the EXACT rational threshold.
4. `headroom_unreachable`: field `states`. Closed under every successor with finite activation; states have finite activation. Contains start, excludes goal. This proves no amount of the declared headroom family connects the endpoints. It is not a claim about every possible infrastructure augmentation.
5. `component_cut`: fields `level`, `states`, `target` (state), `match_bound` (integer). Closed component has the same requirements as `closed_component`, with target excluded. `target` must equal instance.goal. Check `match_bound == max(sum(s[i] == target[i]) for s in states) < n`. The valid MILP cut is sum_i x[i,target[i]] <= match_bound. It excludes a Hamming neighborhood of an unreachable target while preserving every reachable layout.

Artifacts wrap `{schema_version:1, instance:instance.to_dict(), certificate:certificate, result:metadata}`. Checker ignores result metadata for authority. CLI verification can additionally require an expected instance file/fingerprint. Self-contained artifacts certify their declared instance, not the correctness of measured real-system inputs.

## Search API / search.py

`SearchResult` dataclass: `status` (`found`, `unreachable`, `unknown`), `path` (list[State]), `level` (Fraction|None), `cost` (int|None), `expanded` (int), `certificate` (dict|None), `reason` (str), `elapsed_seconds` (float); `to_dict()` serializes metadata.

`plan(instance, level=Fraction(0), max_states=100000, timeout_seconds=30) -> SearchResult` uses A* with an admissible sum-of-unfinished-bundle-costs heuristic. Exhaustion yields a closed-component certificate; a budget stop yields unknown.

`minimum_headroom(instance, max_states=100000, timeout_seconds=30)` uses bottleneck Dijkstra. It minimizes max edge activation, NOT a lexicographic (threshold,cost) single label. The strict-sublevel settled set is the lower certificate. At the found threshold it may run the fixed-level planner to improve path cost, but cost optimality remains outside the independent certificate. Exhaustion gives headroom_unreachable; budget stops give unknown.

## MILP API / milp.py

Use scipy.optimize.milp / HiGHS as an untrusted numerical endpoint optimizer. Variables x(bundle,host), y(host); enforce assignments, allowed hosts, capacities, resource-pool capacities, anti-affinity, host activation, optional drained hosts, and previously checked component cuts. Lexicographic objective is active hosts first, moved workload cost second. Use an integer weight larger than the maximum possible moved workload cost. Verify the returned integral assignment with exact model arithmetic before planning.

`endpoint(instance, level=Fraction(0), drained_hosts=(), cuts=(), time_limit=10) -> EndpointResult` (status, state, active_hosts, moved_cost, solver_status, objective, reason, to_dict). A solver infeasibility/optimality report is not an independently checked mathematical proof. Detect and reject nonintegral, out-of-bound or exact-infeasible assignments.

`optimize_reachable(instance, level=Fraction(0), drained_hosts=(), max_rounds=12, max_states=100000, timeout_seconds=30)` returns a JSON-serializable dict with status, endpoint metadata, exact target instance, checked path artifact, accumulated checked cut artifacts, rounds, and scope. For an unreachable endpoint, require a VALID closed-component certificate, derive a component_cut, independently check it, then add it to the endpoint MILP. Unknown search/budget status cannot justify a cut or an infeasibility claim. A feasible plan may be returned without a claim of independently certified MILP optimality.

## Tests and benchmarks

Use direct counterexamples, exhaustive tiny-state oracles and certificate mutation tests. A separate brute-force enumeration on tiny instances compares reachable sets, shortest costs and threshold minima. Required examples include a fragmented swap, a spare-host detour, copy-buffer overhead, a binding shared pool, rigid anti-affinity, and consolidation whose static 2-host optimum is unreachable from a 3-host start without headroom.

Report all seeds and statuses, especially unknown. Benchmark direct-to-goal greedy moves, endpoint-only MILP, verified planner and component-cut MILP. Publish model/fixture counts, expanded states, certificate sizes, verification cost and all negative cases. No claims about Microsoft infrastructure, production-scale throughput, field optical results, or new theorems.
