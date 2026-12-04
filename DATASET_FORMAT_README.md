# Siemens/SIR datasets (efl-dataset-v3)

`run_test_scenarios.py` writes one efl-dataset-v3 directory per faulty version at
`output/results/<suite>/<program>/v<N>/full/` (`<suite>` is `siemens` or `sir`). The format is specified below
(a verbatim copy of the canonical specification of `defects4j_instrumenter` at commit eb498c7);
`dataset_v3.py` is a verbatim copy of its reference reader, validator and writer, and
`python dataset_v3.py DIR...` validates datasets. Writing needs the `zstd` program. There is no v2 output.

## Siemens/SIR producer notes

- Tests: one row per line of the universe file in file order; `test_id` = `T<line number>`, `name` = the universe
  line (whitespace collapsed). Status `T`/`F` from comparing stdout, exit code and written files with the reference
  (fixed) program; `oracle` = `rc=<exit code of the faulty program>`; `official_trigger` = 0.
- Excluded tests: a timeout (15 s, either program) is status `U`, reason `timeout`; a run without any trace point is
  excluded with reason `empty_trace`.
- A test whose stdin file is missing from the benchmark input is a hard error (`MissingInputError`); so is an empty
  universe.
- Fault locations: one per difflib hunk between the reference and the faulty source (all `.c` files, then the
  header files), in hunk order. `replace` -> `replacement`, `insert` (lines only in the faulty version) ->
  `deletion`, `delete` (lines only in the reference) -> `omission`. Points come from the structural mapping of
  `map_hunk_to_fault_points` (no tests, no traces). Each location has one `lines` entry with the mapping rule
  (`exact_line`, `enclosing_statement`, `definition_use`, `nearest_fallback`, `cosmetic`, `header`, `unmapped`)
  and `line` = first changed faulty line (for an omission: the faulty line before the gap). Rule `cosmetic`
  (blank/comment-only on both sides) gives status `no_code`; a header-file hunk is `unmapped` (no runtime point).
- `cc`: included passing test whose trace contains a point of any location; -1 everywhere when no location is mapped.
- `manifest.inputs` (extra key): sha256 of the universe file and of every reference and faulty source file, the number
  of distinct test input files (stdin and argument files) and the sha256 of their listing; the listing itself is
  `output/results/<suite>/<program>/inputs.sha256` (`sha256  path` lines, paths relative to the program's input
  directory).
- `manifest.instrumenter.code_sha256` covers `dataset_v3.py`, `instrumenter.py`, `repos.py`,
  `run_test_scenarios.py` and `siemens_dataset.py`.

---

# efl-dataset-v3 specification (canonical copy)

`defects4j_efl_instrumenter/dataset_v3.py` is the reference reader, validator and writer. It imports nothing from
this project and can be copied verbatim. `tests/fixtures/toy_v3` is a small valid dataset. The format is
benchmark-neutral; there is no v2 compatibility.

A dataset is one directory, by convention `<benchmark>/<program>/v<bug>/<selection>/`:

| File | Content |
|---|---|
| `manifest.json` | identity, counts, oracle, hashes |
| `traces.bin.zst` | the unique traces |
| `tests.tsv.zst` | all tests in original order |
| `source_map.tsv.zst` | all points |
| `fault.json` | ground truth |

A directory is a dataset if `manifest.json` has `"format": "efl-dataset-v3"` and `"format_version": 3`. Anything else
is an error. Unknown extra JSON keys must be ignored; unknown TSV columns, trace encodings or enum values are errors.
A writer writes to `<directory>.tmp` and renames it. Readers ignore directories that end in `.tmp`.

## Compression and text

- `.zst` files are exactly one Zstandard frame, window log at most 27, no dictionary, with the content size in the
  frame header and a checksum. Any standard decoder works (`ZSTD_decompress`, `zstd -d --long=27`).
- TSV: UTF-8, LF, no quoting or escaping, first line is the header below (same names, same order), every line ends in
  LF. Values never contain tab, CR or LF (a producer replaces or escapes such characters in names).
- JSON: UTF-8.

## traces.bin.zst (uncompressed, little endian, no padding)

| Offset | Type | Value |
|---|---|---|
| 0 | 4 bytes | `EFLT` |
| 4 | u32 | 3 |
| 8 | u32 | id width in bytes `w`: 2 (`u16le`) or 4 (`u32le`) |
| 12 | u64 | number of unique traces `U` |
| 20 | u64 | total number of ids `I` |
| 28 | U x u64 | length (number of ids) of each unique trace |
| 28+8U | I x w bytes | ids of all unique traces, concatenated |

The size is exactly `28 + 8U + wI`. `w` is 2 if the dataset has fewer than 65536 points and 4 otherwise;
`manifest.traces.encoding` says the same. Every id is in 1..N (N = number of points). A trace may have length 0.
Traces are complete: never shortened or collapsed. Unique traces are distinct and ordered by first use in
`tests.tsv` (included tests only), so the first included test always has `trace_index` 0. Passing and failing tests
with the same trace share one entry.

## tests.tsv.zst

Header: `test_id name status cc included trace_index reason oracle official_trigger locations`. One row per test, in
the original order; nothing is dropped.

| Column | Value |
|---|---|
| `test_id` | unique short id, `T<row>` with row from 1 |
| `name` | test name (Java: `Class::method`, parameter index as `[i]`; C: command line). Unique in Defects4J; need not be in general |
| `status` | `T` pass, `F` fail (assertion/exception/oracle mismatch), `U` unknown (timeout, crash, infrastructure), `S` skipped (ignored, assumption not met, no tests) |
| `cc` | `1`: included, passing, and the trace contains a point of at least one fault location. `0` otherwise. `-1` on **every** row if `fault.json` status is `unavailable`: there is no label |
| `included` | `1`: part of the dataset (status T or F, complete trace). `0`: kept for the record only |
| `trace_index` | 0-based unique trace; `-1` if not included |
| `reason` | empty if included; otherwise why not (non-empty, free word such as `ignored`, `timeout`, `trace_cap`, `not_trigger_failure`) |
| `oracle` | free text of the producer. Defects4J: status without agent / status with agent, such as `T/T`, `-` if missing |
| `official_trigger` | `1` if the benchmark lists this test as failing for this bug, else `0` (0 where the benchmark has no such list) |
| `locations` | indices of the fault locations this test executed, comma separated, ascending, empty if none. For included tests of every status this equals {i : trace has a point of `locations[i].points`}. Allows other CC definitions without reading traces |

Expansion (the list of tests an algorithm sees) is the rows with `included=1`, in row order. `status` there is only T
or F. A dataset may have no failing test (`manifest.status`); consumers decide what to do with it.

## source_map.tsv.zst

Header: `id file line column function kind`. Row k (from 1) has `id` = k. `file` is the path inside the buggy
checkout, `line` from 1, `column` 0 if unknown, `function` is a free unique name (Java:
`pkg.Class$Inner#method(descriptor)`; C: function name), `kind` is the kind of point (Java: `line`; C: AST kind).
Several points may have the same file and line. A display name `P<id>` may be used in output only.

## fault.json

| Key | Value |
|---|---|
| `status` | `ok`: every location is mapped. `partial`: at least one location is mapped and at least one is not; `cc=0` may then be a false negative. `unavailable`: no location is mapped, no labels (`cc` = -1) |
| `reason` | empty if `ok`, otherwise the reasons of the locations without points |
| `fault_kind` | `replacement`, `deletion`, `omission`, `mixed` or `none` |
| `label_source` | where the locations come from |
| `fault_point_ids` | sorted union of the points of all locations |
| `label_mismatches` | list of disagreements between label sources and source code; informational |
| `locations` | list, `locations[i].index == i` |

Location: `index`, `file`, `kind` (`replacement` | `deletion` = code of the buggy version that the fix removes |
`omission` = the fix only adds code), `buggy_lines` `[first,last]` or null, `fixed_lines` `[first,last]` or null,
`status`, `reason` (only if not mapped), `points` (sorted ids), `lines`. Location status: `mapped` (has points),
`unmapped` (code, but no point: e.g. a declaration), `unavailable` (no usable label, e.g. an omission without
candidate lines), `no_code` (only blank, comment, brace or import lines; ignored for the dataset status).
`points` is non-empty exactly for `mapped`.

Entry of `lines`: `line`, `rule`, `points`, optionally `file` (omission candidates), `range`, `reason`,
`candidates`, `fld_unrankable`. Rules: `exact` (a point starts on this line), `statement` (a point of the innermost
statement or condition that contains the line), `method_entry` (line of a method signature: first point of that
method), `fld_candidate` (a changed line without code for which the label set names candidate lines),
`unmapped` (with `reason`). Other producers may add rule names; consumers must only use `points` and `status`.

The mapping uses static inputs only: no coverage and no test outcome.

## manifest.json

Required keys (more may be present):

- `format` = `efl-dataset-v3`, `format_version` = 3
- `status`: `ok`, or `no_failing_test` if no included test fails
- `instrumenter` {`name`, `version`, `code_sha256`}
- `benchmark` {`name`, `version`, `project`, `bug`, `subproject`}, all strings (Siemens: project = program, bug =
  version number such as `"3"`, subproject empty)
- `toolchain` {..}, `selection`, `granularity`
- `labels` {`status` (same as in fault.json), `reason`, `fault_kind`, `cc_definition`}
- `counts`: `tests` (rows), `included`, `fail`, `pass` (included only), `cc` (included rows with cc=1; null if
  unavailable), `unique_traces` (U), `unique_events` (I), `events` (sum over included tests), `max_len`, `points` (N)
- `traces` {`encoding`: `u16le`|`u32le`, `zstd_level`, `window_log`: 27}
- `completeness` {`truncated`, `cap`, `excluded_by_reason` {reason: count}}. A test with a truncated trace is never
  included (`reason` `trace_cap` or `disk_guard`)
- `oracle` {`source`, `trigger_set`, `mismatches`}
- `files` {name: {`sha256`, `bytes`, `raw_bytes`}} for the four other files. `sha256` and `raw_bytes` are of the
  **uncompressed** content, `bytes` is the size on disk. Readers check all three.

Defects4J adds: `options`, `instrument_scope`, `execution`, `oracle.failing_set`, `oracle.class_failures`,
`completeness.empty_traces_included`, `completeness.byte_limit`.

## Reading

1. Parse and check the manifest. 2. For each file: size, decompress, length, sha256. 3. Parse `tests.tsv`, keep rows
with `included=1`. 4. Parse the trace header, build offsets from the lengths. 5. The trace of a test is
`ids[offset[i]:offset[i+1]]`. Tests with equal `trace_index` may share one array. The largest files hold hundreds of
millions of ids; keep them in one typed array.

## Differences from reports/storage_study.md section 4

- new columns `official_trigger` and `locations`; statuses U and S; `cc` = -1 and status `unavailable`/`partial`
  instead of `no_ground_truth`
- names are always inline (no `names_ref`)
- always one zstd frame (no split above 256 M ids; one frame can be decoded as a stream)
- empty traces are included
