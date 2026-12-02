#!/usr/bin/env python3
"""Audit the fault-predicate mapping of generated efl-dataset-v2 versions.

For every ``results/<program>/v<N>/full`` dataset this compares

* the fault predicates stored in ``summary.json`` (the mapping the dataset was
  generated with, "stored"), and
* the fault predicates the current mapping code (``run_test_scenarios``)
  derives from the source files alone ("current"),

and reports for both whether any test / any failing test executes them, which
predicate kinds were selected, and whether a statement-level predicate exists
on the changed line(s) or on the enclosing changed statement.

Traces are used ONLY for the audit columns (executed / CC counts); the mapping
itself never looks at tests or traces. Predicate numbering is a pure function
of the faulty source, so the current mapping can be checked against the
stored traces without re-running the tests.

Usage:
    python audit_fault_mapping.py --results <work>/01-instrumentation/results \\
        --input-dir <work>/input --out <work>/fault_mapping_audit.csv
"""

from __future__ import annotations

import argparse
import csv
import gzip
import json
import sys
from collections import Counter
from pathlib import Path

import repos
import run_test_scenarios as rts

MERGE_KINDS = {"IfMerge", "SwitchExit"}


def _read_source_map(path: Path) -> dict[int, dict]:
    with path.open(newline="", encoding="utf-8") as f:
        return {int(r["id"]): r for r in csv.DictReader(f)}


def _read_traces(path: Path):
    """Yield (status, set_of_predicate_ids, cc) per included test."""
    with gzip.open(path, "rt", encoding="utf-8") as f:
        header = f.readline().rstrip("\n").split("\t")
        i_status, i_cc, i_path = header.index("status"), header.index("cc"), header.index("path")
        for line in f:
            parts = line.rstrip("\n").split("\t")
            ids = {int(t) for t in parts[i_path].split() if t.isdigit()}
            yield parts[i_status], ids, parts[i_cc]


def _evaluator_truth(source_changes: list[dict], smap: dict[int, dict], summary_ids: list[int]) -> set[int]:
    """Re-implementation of efl_evaluation.ground_truth fault-predicate derivation."""
    truth: set[int] = set()
    unmapped_files = set()
    for ch in source_changes:
        if ch.get("header") or not ch.get("faulty_lines"):
            continue
        for ln in ch["faulty_lines"]:
            hits = [pid for pid, r in smap.items() if int(r["line"]) == int(ln) and r["file"] == ch["file"]]
            if hits:
                truth.update(hits)
            else:
                unmapped_files.add(ch["file"])
    for pid in summary_ids:
        if pid in smap and smap[pid]["file"] in unmapped_files:
            truth.add(pid)
    return truth


def _desc(ids, smap) -> str:
    return ";".join(f"P{i}@{smap[i]['line']}:{smap[i]['kind']}" if i in smap else f"P{i}@?" for i in sorted(ids))


def _statement_candidates(details: list[dict], points_by_marker: dict[int, object]) -> set[int]:
    """Predicates on the changed lines or of the changed enclosing statement."""
    out: set[int] = set()
    for fd in details:
        if fd.get("header") or fd.get("fault_mapping") not in {"exact_line", "enclosing_statement"}:
            continue
        out.update(fd.get("fault_predicate_ids", []))
    return out


def _category(ids: set[int], smap, executed_any: set[int], executed_fail: set[int], stmt_cands: set[int], header_only: bool,
              changed_lines: set[tuple[str, int]] | None = None) -> str:
    if not ids:
        return "header_only" if header_only else "unmapped"
    if not ids & executed_any:
        return "never_executed"
    if stmt_cands and not ids & stmt_cands:
        return "off_statement"
    # A merge marker on a changed line chosen although statement-level
    # predicates exist. Since v1.4.0 merges are live and may legitimately
    # dominate other (e.g. macro use-site) lines, so only merges *on* a
    # changed line count.
    if stmt_cands and any(
        smap[i]["kind"] in MERGE_KINDS
        and (changed_lines is None or (smap[i]["file"], int(smap[i]["line"])) in changed_lines)
        for i in ids - stmt_cands if i in smap
    ):
        return "merge_with_statement"
    if not ids & executed_fail:
        return "not_executed_by_failing"
    return "ok"


def _diff_category(stored: set[int], current: set[int], smap, executed_any: set[int], hunk_rules: list[str]) -> str:
    """Why the stored mapping differs from the current one (first match wins)."""
    if stored == current:
        return "same"
    if stored and not stored & executed_any:
        return "stored_never_executed"
    if any(smap[i]["kind"] in MERGE_KINDS for i in stored - current if i in smap):
        return "merge_selected"
    if any(r in {"cosmetic", "definition_use"} for r in hunk_rules):
        return "global_or_cosmetic_change"
    if stored - current:
        return "wrong_block"
    return "missing_condition_preds"


def audit_version(ds: Path, input_dir: Path) -> dict:
    summary = json.loads((ds / "summary.json").read_text(encoding="utf-8"))
    changes = json.loads((ds / "source_changes.json").read_text(encoding="utf-8"))
    smap = _read_source_map(ds / "source_map.csv")
    program, version = summary["program"], summary["version"]

    # Current mapping from the sources only.
    info = repos.get_repo_info(program)
    in_repo = repos.find_repo_base(input_dir, program) or (input_dir / program)
    orig_dir = repos.find_orig_dir(in_repo, info)
    faulty_dir = dict(repos.find_version_dirs(in_repo))[version]
    orig_src = repos.resolve_version_sources(orig_dir, None, info)
    faulty_src = repos.resolve_version_sources(orig_dir, faulty_dir, info)
    include_dirs = [faulty_dir, orig_dir]
    for h in faulty_src["h_files"].values():
        if h.parent not in include_dirs:
            include_dirs.append(h.parent)
    extra = repos.detect_compile_flags(faulty_src["h_files"], include_dirs)
    markers, details, points = rts.get_project_fault_markers(
        orig_src["c_files"], faulty_src["c_files"], orig_src["h_files"], faulty_src["h_files"], extra_args=extra
    )
    by_marker = {p.marker: p for p in points}
    # Sanity: predicate numbering must equal the stored source_map.
    for pid, p in by_marker.items():
        r = smap.get(pid)
        if r is None or int(r["line"]) != p.line or r["kind"] != p.kind:
            raise RuntimeError(f"{program}/{version}: source_map mismatch at P{pid}")

    stored = set(summary.get("fault_predicate_ids", []))
    current = set(markers)

    executed_any: set[int] = set()
    executed_fail: set[int] = set()
    n_pass = n_fail = cc_stored_col = cc_stored = cc_current = 0
    eval_stored = _evaluator_truth(changes, smap, sorted(stored))
    eval_current = _evaluator_truth(changes, smap, sorted(current))
    cc_eval_current = 0
    for status, ids, cc in _read_traces(ds / "traces.tsv.gz"):
        executed_any |= ids
        if status == "F":
            n_fail += 1
            executed_fail |= ids
            continue
        n_pass += 1
        cc_stored_col += cc == "1"
        cc_stored += bool(ids & stored)
        cc_current += bool(ids & current)
        cc_eval_current += bool(ids & eval_current)

    header_only = all(c.get("header") for c in changes) if changes else False
    stmt_cands = _statement_candidates(details, by_marker)
    changed_set = {
        (c["file"], int(ln)) for c in changes if not c.get("header") for ln in (c.get("faulty_lines") or [])
    }
    changed_lines = ";".join(
        f"{c['file']}:{','.join(map(str, c.get('faulty_lines') or []))}{'(h)' if c.get('header') else ''}" for c in changes
    )
    return {
        "program": program,
        "version": version,
        "changed_lines": changed_lines,
        "hunks": len(changes),
        "n_pass": n_pass,
        "n_fail": n_fail,
        "stored_ids": " ".join(map(str, sorted(stored))),
        "stored_desc": _desc(stored, smap),
        "stored_executed_any": int(bool(stored & executed_any)),
        "stored_executed_fail": int(bool(stored & executed_fail)),
        "stored_category": _category(stored, smap, executed_any, executed_fail, stmt_cands, header_only, changed_set),
        "stmt_candidates": " ".join(map(str, sorted(stmt_cands))),
        "stmt_candidate_executed": int(bool(stmt_cands & executed_any)),
        "current_ids": " ".join(map(str, sorted(current))),
        "current_desc": _desc(current, smap),
        "current_rule": rts.fault_mapping_summary(details),
        "current_hunk_rules": " ".join(str(d.get("fault_mapping")) for d in details),
        "current_executed_any": int(bool(current & executed_any)),
        "current_executed_fail": int(bool(current & executed_fail)),
        "current_category": _category(current, smap, executed_any, executed_fail, stmt_cands, header_only, changed_set),
        "mapping_changed": int(stored != current),
        "diff_category": _diff_category(stored, current, smap, executed_any, [str(d.get("fault_mapping")) for d in details]),
        "cc_column": cc_stored_col,
        "cc_stored": cc_stored,
        "cc_current": cc_current,
        "evaluator_ids_stored": " ".join(map(str, sorted(eval_stored))),
        "evaluator_ids_current": " ".join(map(str, sorted(eval_current))),
        "evaluator_consistent_current": int(eval_current == current),
        "cc_evaluator_current": cc_eval_current,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--results", type=Path, required=True)
    ap.add_argument("--input-dir", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()

    datasets = sorted(
        args.results.glob("*/v*/full"),
        key=lambda p: (p.parent.parent.name, int(p.parent.name.lstrip("v"))),
    )
    rows = []
    for ds in datasets:
        if not (ds / "summary.json").is_file():
            continue
        rows.append(audit_version(ds, args.input_dir))
    if not rows:
        print("no datasets found", file=sys.stderr)
        return 1
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)

    print(f"versions audited: {len(rows)}  -> {args.out}")
    for col in ("stored_category", "current_category", "current_rule", "diff_category"):
        print(f"{col}: " + ", ".join(f"{k}={v}" for k, v in sorted(Counter(r[col] for r in rows).items())))
    print(f"mapping changed: {sum(r['mapping_changed'] for r in rows)}")
    print(f"evaluator-consistent (current): {sum(r['evaluator_consistent_current'] for r in rows)}/{len(rows)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
