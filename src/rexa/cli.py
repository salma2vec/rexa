"""JSON command-line interface for bounded search and independent checking.

Examples:
    rexa headroom examples/rational_swap.json --output proof.json
    rexa verify proof.json --expected-instance examples/rational_swap.json
    rexa topology examples/rational_swap.json --certificate proof.json --html graph.html
    rexa bench --examples examples --output benchmarks/new-run --seeds 12

Exit codes: 0 completed/verified; 1 rejected proof; 2 invalid input; 3 unknown.
A completed benchmark returns 0 while preserving each method's unknown results.
"""
from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
import stat
import sys
import tempfile

from .model import Instance, parse_level, reject_duplicate_keys
from .search import minimum_headroom, plan
from .verify import verify

MAX_INPUT_BYTES = 32 * 1024 * 1024
ARTIFACT_FIELDS = {"schema_version", "instance", "certificate", "result"}


class InputError(ValueError):
    """A malformed command, schema or input file."""


class CertificateError(Exception):
    def __init__(self, message, result=None):
        super().__init__(message)
        self.result = result or {"valid": False, "kind": None, "message": message}


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise InputError(message)


def _nonnegative(value):
    try:
        number = int(value)
    except (ValueError, TypeError) as error:
        raise argparse.ArgumentTypeError("must be a nonnegative integer") from error
    if number < 0:
        raise argparse.ArgumentTypeError("must be a nonnegative integer")
    return number


def _positive(value):
    number = _nonnegative(value)
    if number == 0:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return number


def _seconds(value):
    try:
        number = float(value)
    except (ValueError, TypeError, OverflowError) as error:
        raise argparse.ArgumentTypeError("must be a finite nonnegative number") from error
    if not math.isfinite(number) or number < 0:
        raise argparse.ArgumentTypeError("must be a finite nonnegative number")
    return number


def _positive_seconds(value):
    number = _seconds(value)
    if number == 0:
        raise argparse.ArgumentTypeError("must be a positive finite number")
    return number


def _reject_constant(value):
    raise InputError(f"nonfinite JSON value is not allowed: {value}")


def _read_json(path):
    """Bound bytes before JSON parsing and reject duplicates at every depth."""
    source = Path(path)
    info = source.stat()
    if not stat.S_ISREG(info.st_mode):
        raise InputError("input must be a regular JSON file")
    if info.st_size > MAX_INPUT_BYTES:
        raise InputError("input exceeds the 32 MiB limit")
    with source.open("rb") as stream:
        raw = stream.read(MAX_INPUT_BYTES + 1)
    if len(raw) > MAX_INPUT_BYTES:
        raise InputError("input exceeds the 32 MiB limit")
    return json.loads(raw.decode("utf-8"), object_pairs_hook=reject_duplicate_keys,
                      parse_constant=_reject_constant)


def _read_instance(path):
    return Instance.from_dict(_read_json(path))


def _artifact_parts(payload):
    if not isinstance(payload, dict) or set(payload) != ARTIFACT_FIELDS:
        raise InputError("artifact must contain exactly schema_version, instance, certificate and result")
    if type(payload["schema_version"]) is not int or payload["schema_version"] != 1:
        raise InputError("unsupported artifact schema_version")
    if not isinstance(payload["result"], dict):
        raise InputError("artifact result must be a metadata object")
    return Instance.from_dict(payload["instance"]), payload["certificate"]


def _checked_artifact(payload, *, expected=None, max_states=200000):
    instance, certificate = _artifact_parts(payload)
    if expected is not None and instance.fingerprint() != expected.fingerprint():
        message = "artifact instance does not match the expected instance fingerprint"
        raise CertificateError(message, {
            "valid": False, "kind": certificate.get("kind") if isinstance(certificate, dict) else None,
            "message": message, "instance_sha256": instance.fingerprint(),
            "expected_instance_sha256": expected.fingerprint(),
        })
    if isinstance(certificate, dict) and str(certificate.get("kind", "")).startswith("factored_"):
        from .compose_verify import verify_composition
        report = verify_composition(instance, certificate, max_states=max_states)
    else:
        report = verify(instance, certificate, max_states=max_states).to_dict()
    if not report["valid"]:
        raise CertificateError(report["message"], report)
    return instance, certificate, report


def _reported_level(value, expected, label):
    try:
        actual = None if value is None else parse_level(value)
    except (ValueError, TypeError, OverflowError) as error:
        raise CertificateError(f"{label} is not an exact reported level") from error
    if actual != expected:
        raise CertificateError(f"{label} disagrees with the checked or requested level")


def _reported_cost(value, expected, label):
    if ((expected is None and value is not None)
            or (expected is not None and (type(value) is not int or value != expected))):
        raise CertificateError(f"{label} disagrees with the independently checked cost")


def _reported_state(instance, value, label):
    if (not isinstance(value, (list, tuple)) or len(value) != len(instance.workloads)
            or any(type(host) is not int or not 0 <= host < len(instance.hosts) for host in value)):
        raise CertificateError(f"{label} must contain one integer host index per bundle")
    return tuple(value)


def _reported_path(instance, value, expected, label):
    if not isinstance(value, (list, tuple)):
        raise CertificateError(f"{label} must be a sequence of placements")
    actual = [list(_reported_state(instance, state, label)) for state in value]
    if actual != expected:
        raise CertificateError(f"{label} disagrees with the independently checked path")


def _search_metadata(instance, metadata, *, status, level, cost, path, kind, label):
    required = {"status", "level", "cost", "path", "certificate_kind"}
    if not isinstance(metadata, dict) or not required <= metadata.keys():
        raise CertificateError(f"{label} is missing required search metadata")
    if metadata["status"] != status or metadata["certificate_kind"] != kind:
        raise CertificateError(f"{label} status or certificate kind disagrees with the checked proof")
    _reported_level(metadata["level"], level, label + " level")
    _reported_cost(metadata["cost"], cost, label + " cost")
    _reported_path(instance, metadata["path"], path, label + " path")


def _endpoint_metadata(instance, metadata, goal, drained, label):
    required = {"status", "state", "active_hosts", "moved_cost", "objective"}
    if not isinstance(metadata, dict) or not required <= metadata.keys():
        raise CertificateError(f"{label} is missing required endpoint metadata")
    if metadata["status"] != "feasible":
        raise CertificateError(f"{label} is not reported as a feasible endpoint")
    state = _reported_state(instance, metadata["state"], label + " state")
    if state != goal:
        raise CertificateError(f"{label} state disagrees with the checked path goal")
    if set(state) & set(drained):
        raise CertificateError(f"{label} occupies a host requested for endpoint draining")
    active = len(set(goal))
    moved = sum(work.move_cost for i, work in enumerate(instance.workloads)
                if goal[i] != instance.start[i])
    objective = (1 + sum(work.move_cost for work in instance.workloads)) * active + moved
    for field, expected in (("active_hosts", active), ("moved_cost", moved), ("objective", objective)):
        if type(metadata[field]) is not int or metadata[field] != expected:
            raise CertificateError(f"{label} {field} disagrees with the checked goal")


def _write_json(path, value):
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=destination.parent,
                                         prefix=".rexa-", suffix=".json.tmp", delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(value, stream, indent=2, ensure_ascii=True, allow_nan=False)
            stream.write("\n")
        os.replace(temporary, destination)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _print_json(value):
    sys.stdout.write(json.dumps(value, indent=2, ensure_ascii=True, allow_nan=False) + "\n")


def _deliver(payload, output, summary):
    if output is None:
        _print_json(payload)
    else:
        _write_json(output, payload)
        _print_json({**summary, "output": str(Path(output))})


def _add_output(parser):
    parser.add_argument("--output", help="write complete JSON here; stdout contains a small summary")


def _add_budget(parser, *, states=100000, positive=True):
    parser.add_argument("--max-states", type=_positive if positive else _nonnegative, default=states)
    parser.add_argument("--timeout", "--timeout-seconds", dest="timeout_seconds",
                        type=_positive_seconds if positive else _seconds, default=30)


def build_parser():
    parser = _Parser(prog="rexa", description="Exact-model reconfiguration + independently checked certificates.")
    sub = parser.add_subparsers(dest="command", required=True, parser_class=_Parser)
    for name, help_text in (("plan", "find a serial migration path at a fixed rational level"),
                            ("headroom", "find the minimum declared headroom or a closed component")):
        command = sub.add_parser(name, help=help_text)
        command.add_argument("instance", help="schema-v1 instance JSON")
        if name == "plan":
            command.add_argument("--level", type=parse_level, default=parse_level(0))
        _add_budget(command)
        command.add_argument("--verify-max-states", type=_positive, default=200000)
        _add_output(command)

    command = sub.add_parser("verify", help="independently check a complete artifact")
    command.add_argument("artifact")
    command.add_argument("--expected-instance", help="also require this instance's canonical fingerprint")
    command.add_argument("--max-states", type=_positive, default=200000)
    _add_output(command)

    command = sub.add_parser("compose", help="solve and independently verify resource factors")
    command.add_argument("mode", choices=("plan", "headroom", "optimize"))
    command.add_argument("instance")
    command.add_argument("--level", type=parse_level, default=parse_level(0))
    command.add_argument("--drain", action="append", default=[], metavar="HOST_ID")
    command.add_argument("--html", help="write a resource-factor inspector; no global graph enumeration")
    command.add_argument("--verify-max-states", type=_positive, default=200000)
    _add_budget(command)
    _add_output(command)

    command = sub.add_parser("topology", help="enumerate the rational H0 capacity filtration")
    command.add_argument("instance")
    _add_budget(command, states=2000, positive=False)
    command.add_argument("--max-edges", type=_nonnegative, default=100000)
    command.add_argument("--html", help="write a self-contained interactive HTML viewer")
    command.add_argument("--certificate", help="attach a verified path or minimum-headroom artifact")
    command.add_argument("--verify-max-states", type=_positive, default=200000)
    _add_output(command)

    command = sub.add_parser("optimize", help="combine numerical endpoint optimization with checked paths/cuts")
    command.add_argument("instance")
    command.add_argument("--level", type=parse_level, default=parse_level(0))
    command.add_argument("--drain", action="append", default=[], metavar="HOST_ID",
                         help="exclude a host from the endpoint; repeat for multiple hosts")
    command.add_argument("--max-rounds", type=_nonnegative, default=12)
    command.add_argument("--verify-max-states", type=_positive, default=200000)
    _add_budget(command, positive=False)
    _add_output(command)

    command = sub.add_parser("bench", help="retain synthetic controls, raw artifacts and every method status")
    command.add_argument("--examples", default="examples", help="directory containing JSON fixtures")
    command.add_argument("--output", required=True, help="new or empty output directory")
    command.add_argument("--seeds", type=_nonnegative, default=12)
    command.add_argument("--max-states", type=_positive, default=5000)
    command.add_argument("--timeout", "--timeout-seconds", dest="timeout_seconds",
                         type=_positive_seconds, default=10)
    return parser


def _search_command(args):
    instance = _read_instance(args.instance)
    kwargs = {"max_states": args.max_states, "timeout_seconds": args.timeout_seconds}
    result = (plan(instance, level=args.level, **kwargs) if args.command == "plan"
              else minimum_headroom(instance, **kwargs))
    expected_kinds = ({"found": "path", "unreachable": "closed_component"}
                      if args.command == "plan" else
                      {"found": "minimum_headroom", "unreachable": "headroom_unreachable"})
    try:
        status, certificate = result.status, result.certificate
        reported_level, reported_cost, reported_path = result.level, result.cost, result.path
    except AttributeError as error:
        raise CertificateError("planner result is missing required metadata") from error
    if type(status) is not str or status not in {*expected_kinds, "unknown"}:
        raise CertificateError("planner returned an unrecognized result status")
    if status != "unknown" and (not isinstance(certificate, dict)
                                or certificate.get("kind") != expected_kinds[status]):
        raise CertificateError("planner result and certificate kind disagree")
    if status == "unknown" and certificate is not None:
        raise CertificateError("an unknown search result cannot publish a conclusive certificate")
    verification = None
    checked_level = args.level if args.command == "plan" else None
    checked_cost, checked_path, kind = None, [], None
    if certificate is not None:
        checked = verify(instance, certificate, max_states=args.verify_max_states)
        if not checked.valid:
            raise CertificateError(checked.message, checked.to_dict())
        verification = checked.to_dict()
        checked_level, checked_cost, kind = checked.level, checked.cost, certificate["kind"]
        checked_path = certificate["path"] if status == "found" else []
        if args.command == "plan" and checked_level != args.level:
            raise CertificateError("planner certificate level differs from the requested level")
    _reported_level(reported_level, checked_level, "planner result level")
    _reported_cost(reported_cost, checked_cost, "planner result cost")
    _reported_path(instance, reported_path, checked_path, "planner result path")
    try:
        metadata = result.to_dict()
    except (AttributeError, KeyError, TypeError, ValueError) as error:
        raise CertificateError("planner result cannot serialize its required metadata") from error
    _search_metadata(instance, metadata, status=status, level=checked_level,
                     cost=checked_cost, path=checked_path, kind=kind, label="serialized search result")
    if not {"expanded", "reason", "elapsed_seconds"} <= metadata.keys():
        raise CertificateError("planner result is missing required diagnostic metadata")
    metadata["verification"] = verification
    artifact = {"schema_version": 1, "instance": instance.to_dict(),
                "certificate": certificate, "result": metadata}
    _deliver(artifact, args.output, {
        "status": status, "level": metadata["level"], "cost": metadata["cost"],
        "expanded": metadata["expanded"], "certificate_kind": metadata["certificate_kind"],
        "verification": verification, "reason": metadata["reason"],
    })
    return 3 if status == "unknown" else 0


def _verify_command(args):
    expected = _read_instance(args.expected_instance) if args.expected_instance else None
    instance, _, report = _checked_artifact(_read_json(args.artifact), expected=expected,
                                           max_states=args.max_states)
    report = {**report, "instance_sha256": instance.fingerprint()}
    _deliver(report, args.output, report)
    return 0


def _compose_command(args):
    from .compose import factored_plan, factored_headroom, factored_optimum
    from .compose_verify import verify_composition
    instance = _read_instance(args.instance)
    hosts = {h.id: i for i, h in enumerate(instance.hosts)}
    if len(set(args.drain)) != len(args.drain) or any(h not in hosts for h in args.drain):
        raise InputError("--drain must name distinct declared host IDs")
    if args.mode != "optimize" and args.drain:
        raise InputError("--drain is only supported for compose optimize")
    if args.mode == "headroom" and args.level != 0:
        raise InputError("compose headroom searches the scalar family; it does not take a fixed --level")
    kwargs = dict(max_states=args.max_states, timeout_seconds=args.timeout_seconds)
    drains = sorted(hosts[h] for h in args.drain)
    result = (factored_plan(instance, args.level, **kwargs) if args.mode == "plan" else
              factored_headroom(instance, **kwargs) if args.mode == "headroom" else
              factored_optimum(instance, args.level, drained_hosts=drains, **kwargs))
    status, certificate = result.get("status"), result.get("certificate")
    target = Instance.from_dict(result["instance"]) if "instance" in result else instance
    if target.fingerprint() != instance.with_goal(target.goal).fingerprint():
        raise CertificateError("composition changed the input model or start")
    if args.mode != "optimize" and target.goal != instance.goal:
        raise CertificateError("composition changed the fixed goal")
    expected = {"plan": {"found": "factored_path", "unreachable": "factored_obstruction"},
                "headroom": {"found": "factored_minimum", "unreachable": "factored_headroom_obstruction"},
                "optimize": {"optimal": "factored_optimum", "infeasible": "factored_infeasible"}}[args.mode]
    report = None
    if status == "unknown":
        if certificate is not None:
            raise CertificateError("unknown composition cannot carry a conclusive certificate")
    else:
        if not isinstance(certificate, dict) or certificate.get("kind") != expected.get(status):
            raise CertificateError("composition status and proof kind disagree")
        report = verify_composition(target, certificate, max_states=args.verify_max_states)
        if not report["valid"]:
            raise CertificateError(report["message"], report)
        if args.mode != "headroom" and parse_level(certificate["level"]) != args.level:
            raise CertificateError("composition proof level differs from the query")
        if args.mode == "optimize" and certificate["drained_hosts"] != drains:
            raise CertificateError("composition proof drain constraint differs from the query")
    metadata = {"status": status, "mode": args.mode, "verification": report,
                "objective": certificate.get("objective") if certificate else None,
                "reason": result.get("reason"), "scope": "resource factors; no global graph enumeration"}
    artifact = {"schema_version": 1, "instance": target.to_dict(), "certificate": certificate, "result": metadata}
    if args.html:
        if certificate is None:
            raise InputError("a factor inspector requires a verified conclusive certificate")
        from .factor_viewer import write_factor_viewer
        write_factor_viewer(target, certificate, report, args.html)
    _deliver(artifact, args.output, metadata)
    return 3 if status == "unknown" else 0


def _topology_command(args):
    from .topology import analyze
    from .viewer import write_viewer

    instance = _read_instance(args.instance)
    path = report = None
    if args.certificate:
        _, certificate, report = _checked_artifact(
            _read_json(args.certificate), expected=instance, max_states=args.verify_max_states)
        if certificate["kind"] not in {"path", "minimum_headroom"}:
            raise InputError("topology --certificate requires a path or minimum_headroom artifact")
        path = certificate["path"]
    result = analyze(instance, max_states=args.max_states, max_edges=args.max_edges,
                     timeout_seconds=args.timeout_seconds)
    if report is not None:
        result["path_verification"] = report
    if args.html:
        write_viewer(instance, result, args.html, path=path, verification=report)
        result["html"] = str(Path(args.html))
    summary = {"status": result["status"], "critical_level": result["critical_level"],
               "observed_connection_level": result["observed_connection_level"],
               "connection_status": result["connection_status"], "counts": result["counts"]}
    if args.html:
        summary["html"] = str(Path(args.html))
    _deliver(result, args.output, summary)
    return 0 if result["status"] == "complete" else 3


def _optimize_command(args):
    from .milp import optimize_reachable

    instance = _read_instance(args.instance)
    hosts = {host.id: index for index, host in enumerate(instance.hosts)}
    if len(set(args.drain)) != len(args.drain) or any(host not in hosts for host in args.drain):
        raise InputError("--drain must name distinct declared host IDs")
    drained = tuple(hosts[host] for host in args.drain)
    result = optimize_reachable(instance, level=args.level,
                                drained_hosts=drained,
                                max_rounds=args.max_rounds, max_states=args.max_states,
                                timeout_seconds=args.timeout_seconds)
    required = {"status", "reason", "level", "endpoint", "target_instance", "path_artifact",
                "cut_artifacts", "rounds"}
    if not isinstance(result, dict) or not required <= result.keys():
        raise CertificateError("optimization result is missing required metadata")
    if (type(result["status"]) is not str
            or result["status"] not in {"found", "unknown", "rejected", "solver_infeasible_reported"}):
        raise CertificateError("optimization returned an unrecognized result status")
    _reported_level(result["level"], args.level, "optimization result level")
    if not isinstance(result["cut_artifacts"], list):
        raise CertificateError("optimization cut_artifacts must be a list")
    artifacts = list(result["cut_artifacts"])
    if any(not isinstance(item, dict) or not isinstance(item.get("certificate"), dict)
           or item["certificate"].get("kind") != "component_cut" for item in artifacts):
        raise CertificateError("optimization returned an unexpected cut certificate kind")
    if result.get("path_artifact") is not None:
        if result["status"] != "found":
            raise CertificateError("optimization reports a checked path with a non-found status")
        artifact = result["path_artifact"]
        if (not isinstance(artifact, dict) or not isinstance(artifact.get("certificate"), dict)
                or artifact["certificate"].get("kind") != "path"):
            raise CertificateError("optimization returned an unexpected path certificate kind")
        artifacts.append(result["path_artifact"])
    checked_path_instance = None
    checked_path_certificate = None
    checked_path_report = None
    for artifact in artifacts:
        try:
            target, certificate, report = _checked_artifact(artifact, max_states=args.verify_max_states)
        except (ValueError, KeyError, TypeError) as error:
            raise CertificateError("optimization produced a malformed artifact") from error
        if target.fingerprint() != instance.with_goal(target.goal).fingerprint():
            raise CertificateError("optimization artifact changes the input model or start")
        _reported_level(report["level"], args.level, "optimization artifact level")
        artifact["result"]["verification"] = report
        if artifact is result["path_artifact"]:
            checked_path_instance, checked_path_certificate, checked_path_report = target, certificate, report
    if result.get("status") == "found" and result.get("path_artifact") is None:
        raise CertificateError("optimization returned found without a checked path artifact")
    if result["status"] == "found":
        try:
            target = Instance.from_dict(result["target_instance"])
        except (ValueError, KeyError, TypeError) as error:
            raise CertificateError("optimization target_instance is missing or malformed") from error
        if target.fingerprint() != checked_path_instance.fingerprint():
            raise CertificateError("optimization target_instance differs from the checked path instance")
        _endpoint_metadata(instance, result["endpoint"], target.goal, drained, "optimization endpoint")
        path_metadata = result["path_artifact"]["result"]
        _endpoint_metadata(instance, path_metadata.get("endpoint"), target.goal, drained,
                           "path artifact endpoint")
        _search_metadata(target, path_metadata.get("search"), status="found", level=args.level,
                         cost=checked_path_report["cost"], path=checked_path_certificate["path"],
                         kind="path", label="path artifact search")
    _deliver(result, args.output, {
        "status": result["status"], "reason": result["reason"],
        "level": result.get("level"), "endpoint": result.get("endpoint"),
        "rounds": result.get("rounds"), "checked_cuts": len(result.get("cut_artifacts", [])),
        "path_verified": result.get("path_artifact") is not None,
    })
    if result["status"] == "found":
        return 0
    if result["status"] == "rejected":
        return 1
    # A numerical infeasibility report is not an independently checked closure.
    return 3


def _bench_command(args):
    from .benchmark import run_suite

    # The benchmark reads instance files itself. Preflight all input bounds and
    # schemas before it creates any retained experiment files.
    for path in sorted(Path(args.examples).glob("*.json")):
        _read_instance(path)
    result = run_suite(args.examples, args.output, seeds=args.seeds,
                       max_states=args.max_states, timeout_seconds=args.timeout_seconds)
    keys = ("cases", "fixed_statuses", "headroom_statuses", "optimized_statuses",
            "greedy_blocked_but_path_found", "static_endpoint_unreachable",
            "all_emitted_certificates_verified", "elapsed_seconds")
    _print_json({"status": "complete", "output": str(Path(args.output)),
                 "summary": str(Path(args.output) / "summary.json"),
                 **{key: result[key] for key in keys if key in result}})
    return 0


def main(argv=None):
    try:
        args = build_parser().parse_args(argv)
        if args.command in {"plan", "headroom"}:
            return _search_command(args)
        return {"verify": _verify_command, "topology": _topology_command,
                "optimize": _optimize_command, "bench": _bench_command,
                "compose": _compose_command}[args.command](args)
    except CertificateError as error:
        _print_json({**error.result, "valid": False, "status": "rejected"})
        return 1
    except (OSError, ValueError, UnicodeError, RecursionError) as error:
        _print_json({"status": "invalid_input", "error": str(error)})
        return 2
    except ModuleNotFoundError as error:
        _print_json({"status": "invalid_input", "error": str(error),
                     "hint": "MILP and benchmarks require the optional milp dependencies."})
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
