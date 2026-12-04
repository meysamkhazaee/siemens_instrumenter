"""Write one Siemens/SIR faulty version as an efl-dataset-v3 directory.

The format is specified in DATASET_FORMAT_README.md; dataset_v3.py is a verbatim copy of the reference
reader, validator and writer and does the encoding. This module only maps the runner's results to the
format:

* tests: one row per universe line, id ``T<line number>``, name = the universe line. Status T/F from the
  oracle comparison; a timeout is ``U`` and excluded (``timeout``); a run without any trace point is
  excluded (``empty_trace``).
* fault locations: one per diff hunk between the reference (fixed) and the faulty source, in hunk order.
  difflib ``replace`` -> replacement, ``insert`` (faulty has extra lines) -> deletion, ``delete``
  -> omission. Mapping rule ``cosmetic`` -> ``no_code``; header-file hunks -> ``unmapped``.
* cc: included passing test whose trace contains a point of a fault location (all -1 if no location is
  mapped).
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any, Iterable, Sequence

import dataset_v3

KIND = {"replace": "replacement", "insert": "deletion", "delete": "omission"}
CC_DEFINITION = "included passing test whose trace contains a point of at least one fault location"
LABEL_SOURCE = "difflib hunks between the reference and the faulty source, mapped to points by source structure"
ORACLE_SOURCE = "stdout, exit code and written files of the reference program on the same test"
GRANULARITY = "ast_basic_block_control_flow"
CODE_FILES = ("dataset_v3.py", "instrumenter.py", "repos.py", "run_test_scenarios.py", "siemens_dataset.py")


def code_sha256(root: Path | None = None) -> str:
    """sha256 over the producer's code files (name, NUL, content, NUL, in this order)."""
    root = root or Path(__file__).resolve().parent
    digest = hashlib.sha256()
    for name in CODE_FILES:
        digest.update(name.encode() + b"\0" + (root / name).read_bytes() + b"\0")
    return digest.hexdigest()


def _span(lines: Sequence[int]) -> list[int] | None:
    return [int(lines[0]), int(lines[-1])] if lines else None


def fault_location(index: int, change: dict[str, Any]) -> dict[str, Any]:
    """One hunk as a v3 fault location.

    ``change`` has the keys of run_test_scenarios.get_project_fault_markers: ``type`` (difflib tag),
    ``file``, ``header``, ``reference_lines``, ``faulty_lines`` (for an omission: the anchor line before
    the gap), ``fault_mapping`` (rule) and ``fault_predicate_ids``.
    """
    tag = change["type"]
    faulty = [int(line) for line in change.get("faulty_lines") or []]
    points = sorted(int(point) for point in change.get("fault_predicate_ids") or [])
    rule = change.get("fault_mapping") or "unmapped"
    if rule == "cosmetic":
        status, reason = "no_code", "only blank or comment lines change"
    elif change.get("header"):
        status, reason = "unmapped", "header file change: no point"
    elif points:
        status, reason = "mapped", ""
    else:
        status, reason = "unmapped", f"no point ({rule})"
    location: dict[str, Any] = {
        "index": index,
        "file": change["file"],
        "kind": KIND[tag],
        "buggy_lines": None if tag == "delete" else _span(faulty),
        "fixed_lines": _span([int(line) for line in change.get("reference_lines") or []]),
        "status": status,
    }
    if reason:
        location["reason"] = reason
    entry: dict[str, Any] = {"line": faulty[0] if faulty else None, "rule": rule, "points": points}
    if len(faulty) > 1:
        entry["range"] = _span(faulty)
    if tag == "delete" and faulty:
        entry["reason"] = "omission anchored on the faulty line before the gap"
    location.update({"points": points if status == "mapped" else [], "lines": [entry]})
    return location


def fault_document(changes: Iterable[dict[str, Any]]) -> dict[str, Any]:
    locations = [fault_location(index, change) for index, change in enumerate(changes)]
    considered = [location for location in locations if location["status"] != "no_code"]
    mapped = [location for location in considered if location["status"] == "mapped"]
    if considered and len(mapped) == len(considered):
        status = "ok"
    elif mapped:
        status = "partial"
    else:
        status = "unavailable"
    reasons = [f"location {loc['index']}: {loc['reason']}" for loc in considered if loc["status"] != "mapped"]
    if status == "unavailable" and not considered:
        reasons = ["no code change"]
    kinds = sorted({location["kind"] for location in considered})
    return {
        "status": status,
        "reason": "; ".join(reasons) if status != "ok" else "",
        "fault_kind": kinds[0] if len(kinds) == 1 else ("mixed" if kinds else "none"),
        "label_source": LABEL_SOURCE,
        "fault_point_ids": sorted(set().union(*(set(loc["points"]) for loc in locations))) if locations else [],
        "label_mismatches": [],
        "locations": locations,
    }


def _clean(text: str) -> str:
    return " ".join(str(text).replace("\t", " ").replace("\r", " ").replace("\n", " ").split())


def test_rows(results: Sequence[dict[str, Any]], fault: dict[str, Any], width: int):
    """(rows, refs, excluded_by_reason) for dataset_v3.write_dataset, in universe order.

    ``results`` entries need ``test_id`` (universe line number), ``raw_line``, ``tag_strict`` (T/F),
    ``timed_out``, ``return_code`` and ``trace_ids`` (point ids, int or str).
    """
    available = fault["status"] != "unavailable"
    per_location = [set(location["points"]) for location in fault["locations"]]
    rows: list[dict[str, Any]] = []
    refs: list[dataset_v3.MemoryTrace | None] = []
    excluded: dict[str, int] = {}
    for result in results:
        ids = [int(point) for point in result["trace_ids"]]
        status = "U" if result.get("timed_out") else result["tag_strict"]
        reason = "timeout" if status == "U" else ("" if ids else "empty_trace")
        included = not reason
        flags = ""
        cc = -1 if not available else 0
        if included:
            covered = set(ids)
            hit = [str(i) for i, points in enumerate(per_location) if points & covered]
            flags = ",".join(hit)
            if available:
                cc = int(status == "T" and bool(hit))
        else:
            excluded[reason] = excluded.get(reason, 0) + 1
        rows.append({
            "test_id": f"T{result['test_id']}",
            "name": _clean(result["raw_line"]),
            "status": status,
            "cc": cc,
            "included": int(included),
            "reason": reason,
            "oracle": f"rc={result['return_code']}",
            "official_trigger": 0,
            "locations": flags,
        })
        refs.append(dataset_v3.MemoryTrace(ids, width) if included else None)
    return rows, refs, excluded


def source_map_rows(points: Iterable[Any], primary_file: str) -> list[list[Any]]:
    """Rows id, file, line, column, function, kind from the instrumenter's points (ids must be 1..N)."""
    rows = [
        [int(p.marker), getattr(p, "file_name", "") or primary_file, int(p.line), int(getattr(p, "col", 0) or 0),
         getattr(p, "func", "main") or "main", getattr(p, "kind", "") or ""]
        for p in points
    ]
    rows.sort(key=lambda row: row[0])
    if [row[0] for row in rows] != list(range(1, len(rows) + 1)):
        raise ValueError("point ids are not 1..N")
    return rows


def write_version(
    destination: Path,
    *,
    suite: str,
    program: str,
    version: int,
    results: Sequence[dict[str, Any]],
    source_map: list[list[Any]],
    changes: Sequence[dict[str, Any]],
    instrumenter_version: str,
    toolchain: dict[str, Any],
    inputs: dict[str, Any],
    code_digest: str | None = None,
) -> dict[str, Any]:
    """Write and validate the dataset; returns the manifest."""
    fault = fault_document(changes)
    width = dataset_v3.id_width(len(source_map))
    rows, refs, excluded = test_rows(results, fault, width)
    has_failure = any(row["included"] and row["status"] == "F" for row in rows)
    manifest = {
        "status": "ok" if has_failure else "no_failing_test",
        "instrumenter": {
            "name": "siemens_instrumenter",
            "version": instrumenter_version,
            "code_sha256": code_digest or code_sha256(),
        },
        "benchmark": {"name": suite, "version": "", "project": program, "bug": str(version), "subproject": ""},
        "toolchain": toolchain,
        "selection": "full",
        "granularity": GRANULARITY,
        "labels": {"status": fault["status"], "reason": fault["reason"], "fault_kind": fault["fault_kind"],
                   "cc_definition": CC_DEFINITION},
        "completeness": {"truncated": 0, "cap": None, "excluded_by_reason": excluded},
        "oracle": {"source": ORACLE_SOURCE, "trigger_set": [], "mismatches": []},
        "inputs": inputs,
    }
    return dataset_v3.write_dataset(destination, manifest=manifest, tests=rows, refs=refs,
                                    source_map=source_map, fault=fault, verify=dataset_v3.Dataset)


def file_digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def input_provenance(
    root: Path, universe: Path, test_files: Iterable[Path], sources: dict[str, Path]
) -> tuple[dict[str, Any], list[tuple[str, str]]]:
    """Checksums of the inputs of one version: (manifest entry, listing of (sha256, relative path)).

    ``test_files`` are the stdin and argument files of the tests; the manifest holds their count and the
    sha256 of the sorted ``sha256  path`` listing (written next to the datasets as inputs.sha256).
    """
    def rel(path: Path) -> str:
        try:
            return path.resolve().relative_to(root.resolve()).as_posix()
        except ValueError:
            return path.resolve().as_posix()

    listing = sorted({(file_digest(path), rel(path)) for path in test_files})
    text = "".join(f"{digest}  {name}\n" for digest, name in listing)
    entry = {
        "universe": {"path": rel(universe), "sha256": file_digest(universe)},
        "test_files": len(listing),
        "test_files_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "sources": {name: file_digest(path) for name, path in sorted(sources.items())},
    }
    return entry, listing
