# Changelog

All notable changes to this project will be documented in this file.
The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [2.0.0] - 2026-12-04

### Changed
- Output is efl-dataset-v3 only (`siemens_dataset.py` + verbatim `dataset_v3.py`), at `results/<suite>/<program>/v<N>/full/`: deduplicated traces, all tests, source map and `fault.json` with one location per diff hunk, and a manifest with sha256s and the instrumenter version. Test ids, statuses, `cc`, fault points and mapping rules are unchanged. Differences from v2: a timeout is status `U` and excluded (v2: `F`; no case in the current data); `cc` is -1 when no hunk is mapped (v2: 0; printtokens v4, v6).
- A test whose stdin file is missing from the benchmark input is now an error (was a warning), as is an empty universe.

### Added
- Input provenance: `manifest.inputs` (sha256 of the universe and source files, count and digest of the test input files) and `results/<suite>/<program>/inputs.sha256`.
- `tests/test_dataset_v3.py`.

### Removed
- The v2 writer (`traces.tsv.gz`, `tests.tsv`, `source_map.csv`, `source_changes.json`, `metadata.json`, `summary.json`, `cache_manifest.json`) and `sync_efl_datasets.py`.

## [1.4.2] - 2026-12-02

### Fixed
- Universe parsing treated quoted `'<'` / `'>...'` arguments as shell redirections. In replace, 66 of 5,542 tests ran with wrong arguments: 56 lost a quoted argument starting with `>` or `<` (dropped as an output redirection), and 10 with a literal `'<'` argument took that `<` as the stdin redirection and passed the real input file as an argument. Command lines are now split shell-style with quoting tracked, and only unquoted `<`, `>`, `>>`, `2>&1`, ... are redirections.

## [1.4.1] - 2026-12-02

### Fixed
- Test outcomes that depend on the process memory layout. `run_test_scenarios.py` now runs programs with ASLR disabled (`personality(ADDR_NO_RANDOMIZE)`, inherited by children; warns if unavailable), a fixed minimal environment, and run-independent argv (the trace path no longer contains the pid). Controlled check (same binary, inputs and environment, two runs): with ASLR on, outputs differ between runs for printtokens2 orig (1 test), printtokens2 v10 (25) and replace v13 (93); with ASLR off, 0. The earlier rerun differences of replace v15 (1 trace) and v23 (26 status flips) are NOT explained by this: v23 is stable with ASLR on and shows no dependence on uninitialised locals, so their cause is unknown.
- Tests without an input file get empty stdin instead of inheriting the runner's stdin. Tests that redirect stdin from a file that does not exist are reported with `[WARN]` (the replace input in `input/siemens` lacked 1,554 of its 2,000 `inputs/input/ruin.*` files, so 1,948 of 5,542 replace tests had run with no input).

### Added
- `tests/test_deterministic_execution.py`.

## [1.4.0] - 2026-12-02

### Fixed
- Placement of after-statement markers (`IfMerge`, loop `*Exit`, `SwitchExit`) in `instrument_source`. They were emitted *inside* the braces generated around an unbraced body, so the `IfMerge` after `if (c) return x;` was dead code and the `Exit` of an unbraced loop fired on every iteration. They are now emitted after the generated closing brace of their own statement (innermost statement first), so a merge runs when control reaches the statement after the if/switch and a loop exit runs once when the loop terminates normally. Fully braced code is instrumented exactly as before.
- Merge/exit markers of different statements that end at the same byte offset (e.g. `for (...) for (...) x;`, `if (a) while (b) x;`) were collapsed into one marker; each statement now keeps its own.
- Fault mapping: merge/exit markers use the scope of their owning statement (the v1.3.0 dead-merge workaround is no longer needed and is inactive).

### Added
- `tests/test_marker_placement.py` (instrument, compile and run: unbraced if-return, unbraced/zero-iteration loops, nested unbraced bodies, else-if chains, switch).
- `check_behavioral_equivalence.py`: runs every universe test against the uninstrumented and the instrumented binary of a target and compares stdout, files written and exit codes.

## [1.3.0] - 2026-12-02

### Fixed
- Fault-predicate mapping (`run_test_scenarios.get_project_fault_markers`). A changed line with no marker on it was mapped to the nearest *preceding* marker in line order, which was often an `IfMerge` emitted inside the generated braces after an unbraced `return` (never executed; schedule v1/v4/v6, schedule2 v2/v3 had `cc = 0` everywhere), a marker in another function, or `P1` for comment-only and `#define` changes. Merge markers on the changed line were selected alongside statement-level ones.
- The mapping is now structural and uses source + diff only: `enclosing_statement` (changed if/loop/switch condition -> condition and branch predicates; changed function signature -> function entry), `exact_line` (non-merge markers on the line), `definition_use` (macro/global definition -> its use sites), `nearest_fallback` (live dominating marker in the same function; also for deletions and commented-out code), `unmapped`; comment-only hunks are `cosmetic` and ignored.

### Added
- `fault_mapping` in `summary.json` and `metadata.json` (plus `fault_predicate_ids` and per-change `fault_mapping_rules` in `metadata.json`, and `fault_mapping` / `fault_predicate_ids` per change in `source_changes.json`).
- Structural metadata on instrumentation points (`Point.meta`: role, owning statement and header lines, region, scope, function lines); it does not change the instrumented output.
- `audit_fault_mapping.py`: compares stored vs current mapping per version and reports executed / CC counts.
- `tests/test_fault_mapping.py`.

## [1.2.0] - 2026-11-24

### Added
- Centralized `VERSION` file as the single source of truth, dynamically read by `instrumenter.py`, `batch_instrument.py`, `run_test_scenarios.py`, and bundled in PyInstaller builds via `build.py` and `instrumenter.spec`.
- Full EFL (Execution-based Fault Localization) dataset pipeline integration:
  - `cmp.v0.v<id>.<repo>.csv`: 3-field standard test ID, strict tag (`T`, `CC`, `F`), and P-point trace.
  - `source_map.csv`: complete mapping of P-points to source files, line numbers, and functions.
  - `source_changes.json`: fault locations, mutation kinds, and reference lines.
  - `metadata.json` and `cache_manifest.json`: dataset provenance and SHA-256 integrity hashes.
  - Automatic mirroring into standard EFL hierarchy `output/results/<repo>/<version>/full/`.
- Automated dataset synchronization script: `sync_efl_datasets.py`.
- Coincidental Correctness (CC) classification and dual dataset generation (`_dataset.txt` binary vs. `_tagged.txt` 3-state).

### Changed
- Refactored `run_test_scenarios.py` to auto-export EFL artifacts during multi-threaded execution.
- Standardized command line `--version` across all runner tools.

## [1.1.0] - 2026-10-16

### Added
- Multi-threaded batch instrumentation (`batch_instrument.py`) with concurrent worker pools.
- Support for legacy K&R C declarations, archaic function prototypes, and older C dialects in Siemens benchmarks.
- Clang/GCC compiler discovery and cross-platform binary compilation.
- Automated removal of physical AST duplicate markers.

## [1.0.0] - 2026-10-16

### Added
- Initial C/C++ AST-based basic block and execution path instrumenter.
- Clang AST JSON/text dump parser and P-point marker injector.
- Standalone executable packaging via PyInstaller (`build.py`).
