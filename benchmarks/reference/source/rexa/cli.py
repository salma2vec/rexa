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
    checked = verify(instance, certificate, max_states=max_states)
    report = checked.to_dict()
    if not checked.valid:
        raise CertificateError(checked.message, report)
    return instance, certificate, report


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
    if result.status not in {*expected_kinds, "unknown"}:
        raise CertificateError("planner returned an unrecognized result status")
    if result.status != "unknown" and (not isinstance(result.certificate, dict)
                                       or result.certificate.get("kind") != expected_kinds[result.status]):
        raise CertificateError("planner result and certificate kind disagree")
    metadata = result.to_dict()
    metadata["verification"] = None
    if result.certificate is not None:
        checked = verify(instance, result.certificate, max_states=args.verify_max_states)
        metadata["verification"] = checked.to_dict()
        if not checked.valid:
            raise CertificateError(checked.message, checked.to_dict())
    elif result.status != "unknown":
        raise CertificateError("planner returned a conclusive result without a certificate")
    if result.status == "unknown" and result.certificate is not None:
        raise CertificateError("an unknown search result cannot publish a conclusive certificate")
    artifact = {"schema_version": 1, "instance": instance.to_dict(),
                "certificate": result.certificate, "result": metadata}
    _deliver(artifact, args.output, {
        "status": result.status, "level": metadata["level"], "cost": result.cost,
        "expanded": result.expanded, "certificate_kind": metadata["certificate_kind"],
        "verification": metadata["verification"], "reason": result.reason,
    })
    return 3 if result.status == "unknown" else 0


def _verify_command(args):
    expected = _read_instance(args.expected_instance) if args.expected_instance else None
    instance, _, report = _checked_artifact(_read_json(args.artifact), expected=expected,
                                           max_states=args.max_states)
    report = {**report, "instance_sha256": instance.fingerprint()}
    _deliver(report, args.output, report)
    return 0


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
    result = optimize_reachable(instance, level=args.level,
                                drained_hosts=tuple(hosts[host] for host in args.drain),
                                max_rounds=args.max_rounds, max_states=args.max_states,
                                timeout_seconds=args.timeout_seconds)
    artifacts = list(result.get("cut_artifacts", []))
    if any(not isinstance(item, dict) or not isinstance(item.get("certificate"), dict)
           or item["certificate"].get("kind") != "component_cut" for item in artifacts):
        raise CertificateError("optimization returned an unexpected cut certificate kind")
    if result.get("path_artifact") is not None:
        artifact = result["path_artifact"]
        if (not isinstance(artifact, dict) or not isinstance(artifact.get("certificate"), dict)
                or artifact["certificate"].get("kind") != "path"):
            raise CertificateError("optimization returned an unexpected path certificate kind")
        artifacts.append(result["path_artifact"])
    for artifact in artifacts:
        target, _, report = _checked_artifact(artifact, max_states=args.verify_max_states)
        if target.fingerprint() != instance.with_goal(target.goal).fingerprint():
            raise CertificateError("optimization artifact changes the input model or start")
        artifact["result"]["verification"] = report
    if result.get("status") == "found" and result.get("path_artifact") is None:
        raise CertificateError("optimization returned found without a checked path artifact")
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
                "optimize": _optimize_command, "bench": _bench_command}[args.command](args)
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
