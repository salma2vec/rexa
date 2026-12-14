# Model and proof boundaries

Rexa plans serial migrations of labeled workload bundles. This document describes the implemented model in [model.py](../src/rexa/model.py), the graph queries in [search.py](../src/rexa/search.py), and the independent checks in [verify.py](../src/rexa/verify.py). All resource arithmetic used for acceptance is integer or rational.

## 1. Stable placement

Let bundles be indexed by `i`, hosts by `h`, and resource coordinates by `r`. Bundle `i` has demand vector $a_i$, copy-overhead vector $o_i$, positive migration cost $w_i$, an allowed-host set, and an optional anti-affinity group. Bundles are indivisible and keep their identities even when their demands are equal.

A state $p$ assigns every bundle to exactly one host. Its stable load is

$$
L_{hr}(p)=\sum_{i:p_i=h}a_{ir}.
$$

At nonnegative rational headroom level $\alpha$, host capacity is $c_{hr}+\alpha b_{hr}$, where $b$ is the declared nonnegative headroom vector. A shared pool $P$ constrains the sum of loads over its host set:

$$
\sum_{h\in P}L_{hr}(p)\le C_{Pr}+\alpha B_{Pr}.
$$

Every assignment must use an allowed host. Distinct bundles in one anti-affinity group cannot share a host. A zero headroom coefficient makes that resource constraint rigid. The scalar family is fixed by the instance; increasing CPU headroom does not implicitly increase memory, add hosts, or change eligibility.

Input JSON uses host and bundle IDs. Internal states use integer host indices. The schema rejects unknown fields, inconsistent dimensions, duplicate IDs, and booleans masquerading as integers. Resource values are bounded nonnegative integers. Levels accept exact rational values; floating-point inputs are rejected.

## 2. One serial migration

A move changes one bundle from `u` to `v` along a declared undirected host link. During copying, both hosts reserve the migrating bundle's demand plus its overhead. Other bundles stay in place:

$$
\widetilde L_{hr}
= L_{hr}(p)
+\mathbf{1}[h=u]o_{ir}
+\mathbf{1}[h=v](a_{ir}+o_{ir}).
$$

After cutover, the source allocation is released. Host capacities, pool capacities, eligibility, and anti-affinity must hold throughout this transfer. Anti-affinity considers both resident copies of the migrating bundle; the two copies do not conflict with each other, but they can conflict with another bundle in the group.

Nonnegative reservations make the peak dominate both stable endpoints. Reversing a move gives the same peak allocation. Together with undirected links, this makes every legal configuration edge reversible.

With zero copy overhead and only per-host capacities, two feasible placements differing in one bundle already have a feasible transfer peak. Pools, copy overhead, and resident-copy policies can add an obstruction. For example, three unit bundles on three capacity-two hosts have a static two-host packing. If a pool covering all hosts has rigid capacity three, any migration temporarily reserves four units and no first move is legal.

This is a declared reservation envelope. Parallel copies, bandwidth, dirty-page convergence, quorum, preemption, and timing deadlines are outside this model.

## 3. Exact activation and the configuration graph

For any host or pool resource constraint, let $q$ be its load, $c$ its base capacity, and $b$ its headroom coefficient. Its required level is

$$
\ell(q,c,b)=
\begin{cases}
0 & q\le c,\\
(q-c)/b & q>c,\ b>0,\\
\infty & q>c,\ b=0.
\end{cases}
$$

A state's activation is the maximum required level across its constraints. Forbidden placements or affinity conflicts have infinite activation. An edge's activation includes both endpoints and the peak; forbidden links also have infinite activation. Code represents infinity as `None`.

At level $\alpha$, the graph $G(\alpha)$ contains the states and edges whose activation is at most $\alpha$. Its vertices are complete workload placements, not physical hosts. Since headroom is nonnegative, $G(\alpha)\subseteq G(\beta)$ for $\alpha\le\beta$. A fixed pair that is connected stays connected as level increases. Total component count can increase when new states appear.

`plan()` requires feasible endpoints at the requested level. A* uses the sum of costs of bundles still away from their target hosts as an admissible heuristic. A completed search returns a path or a closed reachable set. Time/state limits return `unknown` without an unreachability certificate. The returned path certificate checks feasibility and cost accounting; it does not independently prove shortest cost.

## 4. Certificates

Every certificate binds to a canonical instance SHA-256. The checker recomputes reservations and enumerates successors independently; it does not call planner feasibility, transition, or search helpers. Result metadata is never used as proof evidence.

| Kind | Accepted claim |
|---|---|
| `path` | The listed start-to-goal route is feasible at its level; its migration cost is recomputed. |
| `closed_component` | A valid set contains start, excludes goal, and contains every legal successor of every listed state. Goal is unreachable at that level. |
| `minimum_headroom` | A path at the stated level and a strict-sublevel closed set prove the exact rational threshold. |
| `headroom_unreachable` | Closure under every finite-activation edge excludes goal at every finite level of this declared headroom family. |
| `component_cut` | A closed set excluding the target supports the checked Hamming bound described below. |

A closed set need not be minimal, and its listed states need not all be reachable. Starting in the set and preserving membership under every legal successor proves by induction that every reachable state remains inside it. An unfinished frontier does not supply this argument.

`verify(...).valid == False` means the certificate was not accepted, including malformed evidence or a verification-size limit. It does not prove the underlying claim false. Artifacts package the instance, certificate, and descriptive result metadata. Checking against an expected instance prevents a valid proof for a different declared problem from being mistaken for the requested result.

## 5. Minimum headroom

`minimum_headroom()` requires both fixed endpoints to be valid at level zero. Bottleneck Dijkstra minimizes the largest activation along a path:

$$
\alpha^*=\min_{\pi:s\leadsto t}\max_{e\in\pi}\ell(e).
$$

For $\alpha^*>0$, the certificate contains a path feasible at $\alpha^*$ and a set $S$ containing start and excluding goal. Every listed vertex has activation strictly below $\alpha^*$, and every edge leaving a listed vertex with activation strictly below $\alpha^*$ remains in $S$. Thus no path at any smaller level can reach the goal. The path supplies the matching upper bound. At zero, an empty lower set is required and nonnegativity supplies the lower bound.

The search tracks bottleneck level alone. Its returned route has a checked cost but is not optimized for cost among all minimum-headroom paths. Calling `plan()` at the found level performs a separate fixed-level cost search; that search's cost-optimality statement remains distinct from certificate acceptance.

## 6. H0 filtration

[topology.py](../src/rexa/topology.py) enumerates finite-activation states and edges, then processes rational activation events with union-find. At each event it inserts all new vertices before merging components through new edges. It retains the earlier-born component on a merge, with deterministic ties. Bars use half-open intervals; zero-length pairs appear as merge records rather than nonempty bars.

This is H0 of the scalar headroom filtration. It tracks connected components, following the standard persistence framework of [Edelsbrunner, Letscher, and Zomorodian](https://doi.org/10.1007/s00454-002-2885-2). Higher homology is not computed.

Complete enumeration reports the full declared graph. On a budget stop, curves and bars describe only the retained subgraph. An observed connection supplies an upper bound on the connection level; an absent connection supplies no global negative result. The topology report is an analysis artifact, not one of the independently checked certificate kinds.

## 7. Endpoint MILP and verified feedback

[milp.py](../src/rexa/milp.py) uses binary $x_{ih}$ for assignments and $y_h$ for host activation. It enforces exactly one host per bundle, allowed hosts, all stable host/pool capacities, anti-affinity, and

$$
x_{ih}\le y_h,\qquad y_h\le\sum_i x_{ih}.
$$

Drained hosts have zero endpoint assignments. They remain available for intermediate migrations unless excluded by the instance itself.

The endpoint objective is

$$
\min\;W\sum_h y_h
+\sum_i\sum_{h\ne s_i}w_i x_{ih},
\qquad W=1+\sum_i w_i.
$$

This integer weight makes active-host count primary and changed-bundle placement cost secondary. **Endpoint `moved_cost` counts bundles whose final host differs from start. It is not actual route migration cost.** A route can move a bundle repeatedly or move an initially correct bundle away and back. Path cost charges every move.

[SciPy's MILP interface](https://docs.scipy.org/doc/scipy-1.17.0/reference/generated/scipy.optimize.milp.html) converts the problem to floating-point arrays and delegates to HiGHS. Rexa rejects malformed, nonfinite, out-of-bound, or nonintegral solver assignments; near-binary values are rounded within `1e-7` and every resulting constraint is checked exactly. The objective is recomputed from the assignment. Solver optimality and infeasibility reports remain numerical reports.

For an unreachable target $t$, independently verify a closed set $S$ containing start and excluding $t$. Compute

$$
b=\max_{p\in S}\sum_i\mathbf{1}[p_i=t_i] < n.
$$

The support inequality

$$
\sum_i x_{i,t_i}\le b
$$

is valid for every reachable endpoint: closure gives $R(s)\subseteq S$, and $b$ bounds the target agreement of every state in $S$. It excludes states with Hamming distance from $t$ smaller than $n-b$, including $t$ itself. The checker verifies closure and recomputes $b$ before the cut reaches the MILP. Cuts are reusable only for the same model, start, and exact level.

`optimize_reachable()` alternates numerical endpoint optimization and exact planning. It returns `found` only with an independently accepted path artifact. Unknown search cannot generate a cut. Final numerical infeasibility is labeled `solver_infeasible_reported`; it is not promoted to a mathematical proof. Limits are shared across rounds, and wall-clock checks are cooperative between stages.
