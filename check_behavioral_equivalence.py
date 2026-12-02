#!/usr/bin/env python3
"""Check that instrumented binaries behave like the uninstrumented programs.

For each requested (repo, version) the original sources of that target are
compiled without instrumentation (same gcc command as batch_instrument.py) and
every test of the universe is run against both binaries. stdout and files
written to the working directory must be identical; exit-code-only differences
are reported separately (e.g. schedule's ``main`` ends with ``return;``, so its
exit status is undefined). The instrumented
binary runs with ``--p-output /dev/null``.

Example:
    python check_behavioral_equivalence.py -i input/siemens -s output/siemens \
        --repos all --versions orig,v1 -j 12
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import repos
import run_test_scenarios as rts


def _run(cmd, stdin_data, cwd):
    try:
        r = subprocess.run(cmd, input=stdin_data, capture_output=True, timeout=15, cwd=str(cwd), env=repos.EXEC_ENV)
        return r.stdout, r.returncode, rts._snapshot_dir_files(cwd)
    except subprocess.TimeoutExpired:
        return None, "timeout", {}


def build_plain(repo: str, version: str, input_base: Path, out_dir: Path) -> Path:
    info = repos.get_repo_info(repo)
    base = repos.find_repo_base(input_base, repo) or (input_base / repo)
    orig_dir = repos.find_orig_dir(base, info)
    version_dir = None if version == "orig" else dict(repos.find_version_dirs(base))[version]
    sources = repos.resolve_version_sources(orig_dir, version_dir, info)
    include = []
    for d in [version_dir, orig_dir, *[h.parent for h in sources["h_files"].values()]]:
        if d is not None and str(d) not in include:
            include.append(str(d))
    exe = out_dir / f"{repo}_{version}_plain.exe"
    cmd = [repos.find_gcc(), "-std=gnu89", "-w", *[str(p) for p in sources["c_files"].values()],
           "-o", str(exe), *[a for d in include for a in ("-I", d)], "-lm"]
    if any(Path(rel).name == "config.h" for rel in sources["h_files"]):
        cmd.append("-DHAVE_CONFIG_H")
    res = repos.run_c_compile(cmd)
    if res.returncode != 0:
        raise RuntimeError(f"plain build failed for {repo} {version}: {res.stderr[:500]}")
    return exe


def check_target(repo: str, version: str, input_base: Path, siemens_dir: Path, jobs: int) -> dict:
    info = repos.get_repo_info(repo)
    stem = info["exe_stem"]
    instr_exe = siemens_dir / repo / version / f"{stem}.exe"
    if not instr_exe.is_file():
        return {"repo": repo, "version": version, "error": f"missing {instr_exe}"}
    assets = rts._find_siemens_assets_dir(input_base, siemens_dir / repo, repo)
    tests = rts.parse_universe_tests(rts._find_universe_file(assets), assets, siemens_dir / repo)
    mismatches = []
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        plain_exe = build_plain(repo, version, input_base, tmp)

        def one(item):
            stdin_file = item["stdin_file"]
            stdin_data = stdin_file.read_bytes() if (stdin_file and stdin_file.is_file()) else b""
            cwd_a = rts._get_worker_cwd(tmp, "plain")
            res_a = _run([str(plain_exe), *item["args"]], stdin_data, cwd_a)
            cwd_b = rts._get_worker_cwd(tmp, "instr")
            res_b = _run([str(instr_exe), "--p-output", os.devnull, *item["args"]], stdin_data, cwd_b)
            same_output = res_a[0] == res_b[0] and res_a[2] == res_b[2]
            return item["test_id"], same_output, res_a[1] == res_b[1]

        rc_only = []
        with ThreadPoolExecutor(max_workers=jobs) as ex:
            for test_id, same_output, same_rc in ex.map(one, tests):
                if not same_output:
                    mismatches.append(test_id)
                elif not same_rc:
                    rc_only.append(test_id)
    return {"repo": repo, "version": version, "tests": len(tests), "mismatches": len(mismatches),
            "exit_code_only": len(rc_only), "mismatch_ids": mismatches[:50], "exit_code_only_ids": rc_only[:50]}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("-i", "--input-dir", default="input/siemens")
    ap.add_argument("-s", "--siemens-dir", default="output/siemens", help="batch_instrument.py output dir")
    ap.add_argument("--repos", default="all")
    ap.add_argument("--versions", default="orig,v1", help="comma list, or 'all'")
    ap.add_argument("-j", "--jobs", type=int, default=8)
    ap.add_argument("--json", help="write the per-target results here")
    args = ap.parse_args()
    repos.disable_aslr_for_children()
    input_base = Path(args.input_dir).resolve()
    siemens_dir = Path(args.siemens_dir).resolve()
    repo_list = repos.CLASSIC_SIEMENS_REPOS if args.repos == "all" else args.repos.split(",")
    results = []
    for repo in repo_list:
        if args.versions == "all":
            base = repos.find_repo_base(input_base, repo) or (input_base / repo)
            versions = ["orig"] + [v for v, _ in repos.find_version_dirs(base)]
        else:
            versions = args.versions.split(",")
        for version in versions:
            r = check_target(repo, version, input_base, siemens_dir, args.jobs)
            results.append(r)
            print(json.dumps({k: v for k, v in r.items() if not k.endswith("_ids")}), flush=True)
    if args.json:
        Path(args.json).write_text(json.dumps(results, indent=2), encoding="utf-8")
    bad = [r for r in results if r.get("error") or r.get("mismatches")]
    rc = [r for r in results if r.get("exit_code_only")]
    print(f"targets={len(results)} with_output_mismatch_or_error={len(bad)} with_exit_code_only_diff={len(rc)}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
