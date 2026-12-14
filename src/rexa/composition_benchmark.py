"""Deterministic factorization panel, including deliberately coupled controls."""
from __future__ import annotations
import argparse
from dataclasses import replace
import json
from pathlib import Path

from .compose import factored_headroom, factored_optimum
from .compose_verify import verify_composition
from .exact import exact_reachable_optimum
from .factor import factor_report
from .model import Host, Workload, Instance, Pool


def independent_islands(n, *, coupled=False):
    if type(n) is not int or not 1 <= n <= 32:
        raise ValueError("island count must be an integer in 1..32")
    demands = [4 + i % 4 for i in range(n)]
    hosts = tuple(Host(f"h{i}", (2*demands[i//2]-2,), (1,)) for i in range(2*n))
    workloads = tuple(Workload(f"w{i}", (demands[i//2],), (0,), 1+i%3,
                              (2*(i//2), 2*(i//2)+1), None) for i in range(2*n))
    pools = (Pool("coupling-control", tuple(range(2*n)), (1000,), (0,)),) if coupled else ()
    return Instance(f"islands-{n}-{'coupled' if coupled else 'independent'}", ("memory",),
        hosts, workloads, pools, tuple((2*i, 2*i+1) for i in range(n)),
        tuple(range(2*n)), tuple(i ^ 1 for i in range(2*n)))


def run_panel(output, *, max_states=128):
    destination = Path(output); destination.mkdir(parents=True, exist_ok=True)
    rows = []
    for n, coupled in [(1, False), (2, False), (3, False), (6, False), (10, False),
                       (12, False), (2, True), (6, True), (12, True)]:
        instance = independent_islands(n, coupled=coupled)
        flat = exact_reachable_optimum(instance, 2, max_states=max_states)
        result = factored_optimum(instance, 2, max_states=max_states)
        threshold = factored_headroom(instance, max_states=max_states)
        checked = None
        if result["certificate"] is not None:
            target = Instance.from_dict(result["instance"])
            checked = verify_composition(target, result["certificate"])
            if not checked["valid"]:
                raise RuntimeError(checked)
        headroom_checked = None
        if threshold["certificate"] is not None:
            headroom_checked = verify_composition(instance, threshold["certificate"])
            if not headroom_checked["valid"]:
                raise RuntimeError(headroom_checked)
        if flat["status"] == "optimal" and result["status"] == "optimal" and flat["objective"] != result["objective"]:
            raise RuntimeError("flat/factored objective disagreement")
        row = {"case": instance.name, **factor_report(instance), "state_budget": max_states,
               "flat_status": flat["status"], "flat_discovered": len(flat["states"]),
               "factored_status": result["status"], "factored_enumerated": result.get("enumerated_states"),
               "objective": result.get("objective"), "headroom_status": threshold["status"],
               "threshold": threshold.get("level"), "verified": checked,
               "headroom_verified": headroom_checked}
        rows.append(row)
        (destination / f"{instance.name}.json").write_text(json.dumps({
            "instance": instance.to_dict(), "row": row, "optimum": result, "headroom": threshold}, indent=2) + "\n")
    report = {"schema_version": 1, "cases": rows,
              "scope": "synthetic independent resource islands and conservative shared-pool controls; no cloud trace or runtime speed claim"}
    (destination / "summary.json").write_text(json.dumps(report, indent=2) + "\n")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    report = run_panel(args.output)
    print(json.dumps({"cases": len(report["cases"]), "output": args.output}))


if __name__ == "__main__":
    main()
