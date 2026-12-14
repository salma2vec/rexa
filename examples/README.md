# Examples

All inputs are synthetic. Resources use integer units; `level` multiplies each declared headroom vector. Every fixed endpoint below is feasible at level zero.

| Instance | What it isolates | Fixed path at zero | Minimum level |
|---|---|---|---|
| `fragmented_swap.json` | Two six-unit bundles on ten-unit hosts | Unreachable | 2 |
| `rational_swap.json` | Same swap, three units of capacity per level | Unreachable | 2/3 |
| `spare_host.json` | An empty six-unit staging host | Three moves | 0 |
| `vector_lock.json` | Orthogonal CPU / memory pressure | Unreachable | 1 |
| `copy_buffer.json` | Temporary buffers at source + destination | Unreachable | 1 |
| `shared_pool.json` | A pool must reserve both physical copies | Unreachable | 2 |
| `affinity_lock.json` | Two replica bundles cannot share a host | Unreachable | No finite level |
| `consolidation_trap.json` | Static two-host packing, zero migration slack | Unreachable | 4 |
| `consolidation_open.json` | Same packing with four spare pool units | One move | 0 |
| `optical_edge.json` | Synthetic receiver-compute bundles, replica isolation + memory pool | Unreachable | 1 |

The optical example concerns placement of compute workloads only. It contains no instrument telemetry, optical-quality measurement or hardware timing result.

## Plan, check, inspect

```bash
rexa plan examples/spare_host.json --output route.json
rexa verify route.json --expected-instance examples/spare_host.json
rexa headroom examples/rational_swap.json --output threshold.json
rexa topology examples/rational_swap.json --certificate threshold.json --html explorer.html
```

Open `explorer.html` locally. The slider selects exact graph event levels. Click a state to inspect host loads; path steps show the source reservation, duplicate copy and released source after cutover. The graph contains placements and reversible one-bundle transfers. Its component curve is H0 information; it does not include higher-dimensional cells.

## Reachable consolidation

```bash
rexa optimize examples/consolidation_trap.json --output reachable.json
rexa optimize examples/consolidation_trap.json --level 4 --output expanded.json
```

The static optimizer can place demands 6 / 4 / 6 / 4 on two ten-unit hosts. Initially they occupy three hosts and consume all 20 units of the shared pool. Any migration creates a second physical copy, so zero-headroom search returns a closed component containing only the start. The checked-cut optimizer keeps three hosts. Four extra pool units allow a four-unit bundle to move and free the third host.

`--drain HOST_ID` constrains the final endpoint only. A path may use that host temporarily; a failed or physically unavailable host needs a different input model.

## Artifact authority

Artifacts contain the exact instance, its fingerprint, the certificate and diagnostic metadata. `rexa verify` recomputes the certificate; it does not trust the metadata. Supply `--expected-instance` when verifying a result against a separately retained input.

Exit codes: 0 for a completed checked result (including certified unreachability), 1 for a rejected proof, 2 for invalid input, 3 for an unresolved or solver-only result. Benchmark completion uses 0 and retains all case statuses, including the expected unknown control.
