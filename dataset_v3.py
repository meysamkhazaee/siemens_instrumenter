"""efl-dataset-v3: reference reader, validator and streaming writer.

Self-contained and benchmark-neutral: copy this file verbatim into other tools. The specification is
DATASET_FORMAT_README.md. Standard library only; zstd comes from the `zstandard` package, from Python 3.14's
`compression.zstd` or from the `zstd` program (reading), and from the `zstd` program (writing).

    python dataset_v3.py DIRECTORY...      validate datasets
"""
from __future__ import annotations

import array
import gzip
import hashlib
import json
import os
import shutil
import struct
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator, Protocol

FORMAT = "efl-dataset-v3"
MAGIC = b"EFLT"
WINDOW_LOG = 27
HEADER = struct.Struct("<4sIIQQ")
TEST_COLUMNS = ["test_id", "name", "status", "cc", "included", "trace_index", "reason", "oracle",
                "official_trigger", "locations"]
MAP_COLUMNS = ["id", "file", "line", "column", "function", "kind"]
FILES = ("traces.bin.zst", "tests.tsv.zst", "source_map.tsv.zst", "fault.json")
WIDTH = {"u16le": 2, "u32le": 4}


class DatasetError(ValueError):
    pass


def decompress(path: Path) -> bytes:
    try:
        try:
            from compression import zstd  # type: ignore  # Python >= 3.14
            return zstd.decompress(path.read_bytes(), options={zstd.DecompressionParameter.window_log_max: WINDOW_LOG})
        except ImportError:
            pass
        try:
            import zstandard
            with path.open("rb") as stream:
                reader = zstandard.ZstdDecompressor(max_window_size=1 << WINDOW_LOG).stream_reader(
                    stream, read_across_frames=True)
                data = reader.read()
            return data
        except ImportError:
            pass
    except DatasetError:
        raise
    except Exception as error:
        raise DatasetError(f"{path}: zstd: {error}") from error
    done = subprocess.run(["zstd", "-dcq", f"--long={WINDOW_LOG}", str(path)], stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, check=False)
    if done.returncode:
        raise DatasetError(f"{path}: zstd: {done.stderr.decode(errors='replace').strip()}")
    return done.stdout


@dataclass(frozen=True)
class Test:
    test_id: str
    name: str
    status: str
    cc: int
    included: bool
    trace_index: int
    reason: str
    oracle: str
    official_trigger: bool
    locations: tuple[int, ...]


class Dataset:
    """Loads one dataset directory; every hash and count is checked."""

    def __init__(self, directory: Path):
        self.directory = Path(directory)
        try:
            self.manifest = json.loads((self.directory / "manifest.json").read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise DatasetError(f"{self.directory}: manifest.json: {error}") from error
        m = self.manifest
        if m.get("format") != FORMAT or m.get("format_version") != 3:
            raise DatasetError(f"unknown format {m.get('format')!r} version {m.get('format_version')!r}")
        encoding = m["traces"]["encoding"]
        if encoding not in WIDTH:
            raise DatasetError(f"unknown trace encoding {encoding!r}")
        self.width = WIDTH[encoding]
        self.fault = json.loads(self._content("fault.json").decode("utf-8"))
        self.source_map = self._table("source_map.tsv.zst", MAP_COLUMNS)
        self.tests = [
            Test(r[0], r[1], r[2], int(r[3]), r[4] == "1", int(r[5]), r[6], r[7], r[8] == "1",
                 tuple(int(x) for x in r[9].split(",") if x))
            for r in self._table("tests.tsv.zst", TEST_COLUMNS)]
        self._traces()
        self._check()

    def _content(self, name: str) -> bytes:
        entry = self.manifest["files"].get(name)
        path = self.directory / name
        if entry is None or not path.is_file():
            raise DatasetError(f"missing {name}")
        if path.stat().st_size != entry["bytes"]:
            raise DatasetError(f"{name}: size differs from the manifest")
        data = decompress(path) if name.endswith(".zst") else path.read_bytes()
        if len(data) != entry["raw_bytes"] or hashlib.sha256(data).hexdigest() != entry["sha256"]:
            raise DatasetError(f"{name}: content differs from the manifest")
        return data

    def _table(self, name: str, columns: list[str]) -> list[list[str]]:
        rows = [line.split("\t") for line in self._content(name).decode("utf-8").split("\n")[:-1]]
        if not rows or rows[0] != columns or any(len(r) != len(columns) for r in rows):
            raise DatasetError(f"{name}: unexpected columns")
        return rows[1:]

    def _traces(self) -> None:
        data = self._content("traces.bin.zst")
        magic, version, width, n_unique, n_ids = HEADER.unpack_from(data)
        if magic != MAGIC or version != 3 or width != self.width:
            raise DatasetError("bad trace header")
        start = HEADER.size + 8 * n_unique
        if len(data) != start + n_ids * width:
            raise DatasetError("trace section has a wrong length")
        self.lengths = list(struct.unpack_from(f"<{n_unique}Q", data, HEADER.size))
        self._ids = array.array("H" if width == 2 else "I")
        assert self._ids.itemsize == width
        self._ids.frombytes(memoryview(data)[start:])
        if sys.byteorder == "big":
            self._ids.byteswap()
        self._offsets = [0]
        for length in self.lengths:
            self._offsets.append(self._offsets[-1] + length)
        if self._offsets[-1] != n_ids:
            raise DatasetError("trace lengths do not add up")

    def trace(self, index: int) -> array.array:
        return self._ids[self._offsets[index]:self._offsets[index + 1]]

    def expanded(self) -> Iterator[tuple[Test, array.array]]:
        """Included tests in original order with their id sequence."""
        for test in self.tests:
            if test.included:
                yield test, self.trace(test.trace_index)

    def _check(self) -> None:
        def require(condition: bool, message: str) -> None:
            if not condition:
                raise DatasetError(message)
        n_points = len(self.source_map)
        for key in ("instrumenter", "benchmark", "toolchain", "selection", "granularity", "status", "labels",
                    "completeness", "oracle", "counts", "traces", "files"):
            require(key in self.manifest, f"manifest key {key}")
        for key in ("name", "version", "project", "bug", "subproject"):
            require(isinstance(self.manifest["benchmark"].get(key), str), f"manifest benchmark.{key}")
        require(self.fault["status"] in ("ok", "partial", "unavailable"), "fault status")
        require(self.manifest["labels"].get("status") == self.fault["status"], "label status differs from fault.json")
        require(self.fault["status"] == "ok" or bool(self.fault["reason"]), "label status without a reason")
        require(self.width == id_width(n_points), "id width does not follow the number of points")
        for number, location in enumerate(self.fault["locations"]):
            require(location["index"] == number, "fault location order")
            require(location["status"] in ("mapped", "unmapped", "unavailable", "no_code"), "fault location status")
            require((location["status"] == "mapped") == bool(location["points"]), "fault location points")
        require([r[0] for r in self.source_map] == [str(i + 1) for i in range(n_points)], "point ids are not 1..N")
        require((max(self._ids, default=1) <= n_points) and (min(self._ids, default=1) >= 1), "trace id out of range")
        next_index, seen = 0, set()
        available = self.fault["status"] != "unavailable"
        per_location = [set(l["points"]) for l in self.fault["locations"]]
        visited: dict[int, set[int]] = {}
        for test in self.tests:
            require(test.status in ("T", "F", "U", "S"), f"{test.test_id}: status")
            require(test.test_id not in seen, f"{test.test_id}: duplicate id")
            seen.add(test.test_id)
            if not test.included:
                require(test.trace_index == -1 and bool(test.reason), f"{test.test_id}: excluded without reason")
                continue
            require(test.status in ("T", "F") and not test.reason, f"{test.test_id}: included with status {test.status}")
            require(0 <= test.trace_index <= next_index, f"{test.test_id}: trace order")
            next_index = max(next_index, test.trace_index + 1)
            if test.trace_index not in visited:
                visited[test.trace_index] = set(self.trace(test.trace_index))
            points = visited[test.trace_index]
            flags = tuple(i for i, l in enumerate(per_location) if l & points)
            require(flags == test.locations, f"{test.test_id}: location flags")
            cc = -1 if not available else int(test.status == "T" and bool(flags))
            require(test.cc == cc, f"{test.test_id}: cc label")
        require(next_index == len(self.lengths), "unused traces")
        union = sorted(set().union(*per_location)) if per_location else []
        require(self.fault["fault_point_ids"] == union, "fault point union")
        included = [t for t in self.tests if t.included]
        expected = {
            "tests": len(self.tests), "included": len(included),
            "fail": sum(t.status == "F" for t in included), "pass": sum(t.status == "T" for t in included),
            "cc": sum(t.cc == 1 for t in included) if available else None,
            "unique_traces": len(self.lengths), "unique_events": len(self._ids),
            "events": sum(self.lengths[t.trace_index] for t in included),
            "max_len": max(self.lengths, default=0), "points": n_points,
        }
        for key, value in expected.items():
            require(self.manifest["counts"][key] == value, f"count {key}: {self.manifest['counts'][key]} != {value}")


_BLOCK = 1 << 20


def id_width(n_points: int) -> int:
    return 2 if n_points < 65536 else 4


class Trace(Protocol):
    """Anything the writer accepts as a trace; sha256 is over the id bytes."""

    length: int
    sha256: str
    width: int

    def blocks(self) -> Iterable[bytes]: ...


class MemoryTrace:
    """A trace held in memory."""

    def __init__(self, ids: Iterable[int], width: int):
        values = array.array("H" if width == 2 else "I", ids)
        if sys.byteorder == "big":
            values.byteswap()
        self._data = values.tobytes()
        self.length, self.width = len(values), width
        self.sha256 = hashlib.sha256(self._data).hexdigest()

    def blocks(self) -> Iterable[bytes]:
        yield self._data


@dataclass(frozen=True)
class TraceRef:
    """A trace stored as one gzip member of a raw file: ``length`` little-endian ids of ``width`` bytes."""

    path: Path
    offset: int
    size: int
    length: int
    sha256: str
    width: int

    def blocks(self) -> Iterable[bytes]:
        with self.path.open("rb") as raw:
            raw.seek(self.offset)
            with gzip.GzipFile(fileobj=raw) as stream:
                # a gzip reader would continue into the next member: stop after the known length
                left = self.length * self.width
                while left:
                    block = stream.read(min(_BLOCK, left))
                    if not block:
                        raise RuntimeError(f"truncated trace segment in {self.path}")
                    left -= len(block)
                    yield block


class ZstdFile:
    def __init__(self, path: Path, level: int, size: int):
        self.path, self.size, self.digest, self.raw_bytes = path, size, hashlib.sha256(), 0
        self.process = subprocess.Popen(
            ["zstd", "-q", "-f", f"-{level}", f"--long={WINDOW_LOG}", "-T1", f"--stream-size={size}", "-o", str(path)],
            stdin=subprocess.PIPE, stderr=subprocess.PIPE)

    def write(self, data: bytes) -> None:
        self.digest.update(data)
        self.raw_bytes += len(data)
        self.process.stdin.write(data)  # type: ignore[union-attr]

    def close(self) -> dict[str, Any]:
        _, error = self.process.communicate()
        if self.process.returncode or self.raw_bytes != self.size:
            raise RuntimeError(f"zstd failed for {self.path}: {error.decode(errors='replace')}")
        return {"sha256": self.digest.hexdigest(), "bytes": self.path.stat().st_size, "raw_bytes": self.raw_bytes}


def compress(path: Path, data: bytes, level: int = 19) -> dict[str, Any]:
    target = ZstdFile(path, level, len(data))
    target.write(data)
    return target.close()


def _table(columns: list[str], rows: Iterable[list[Any]]) -> bytes:
    lines = ["\t".join(columns)]
    for row in rows:
        values = [str(v) for v in row]
        if len(values) != len(columns) or any(c in v for v in values for c in "\t\n\r"):
            raise ValueError(f"bad table row: {values}")
        lines.append("\t".join(values))
    return ("\n".join(lines) + "\n").encode("utf-8")


def write_dataset(
    destination: Path,
    *,
    manifest: dict[str, Any],
    tests: list[dict[str, Any]],
    refs: list[Trace | None],
    source_map: list[list[Any]],
    fault: dict[str, Any],
    verify: Callable[[Path], Any] | None = None,
) -> dict[str, Any]:
    """Write to a temporary directory, optionally verify it, then rename.

    ``manifest`` holds the producer's keys (see the specification); format, counts, traces and files are added.
    ``tests`` rows are dicts with every test column but trace_index, in original order; ``refs`` has the trace of
    each included test and None otherwise. ``source_map`` rows follow MAP_COLUMNS with ids 1..N.
    """
    width = id_width(len(source_map))
    unique: dict[tuple[int, str], int] = {}
    order: list[Trace] = []
    for row, ref in zip(tests, refs, strict=True):
        row["trace_index"] = -1
        if row["included"]:
            if ref is None or ref.width != width:
                raise ValueError(f"{row['test_id']}: included without a trace of id width {width}")
            key = (ref.length, ref.sha256)
            if key not in unique:
                unique[key] = len(order)
                order.append(ref)
            row["trace_index"] = unique[key]
    total = sum(ref.length for ref in order)
    included = [row for row in tests if row["included"]]
    level = 19 if total <= 100_000_000 else 9
    temporary = destination.with_name(destination.name + ".tmp")
    shutil.rmtree(temporary, ignore_errors=True)
    temporary.mkdir(parents=True)
    files: dict[str, Any] = {}
    size = HEADER.size + 8 * len(order) + width * total
    out = ZstdFile(temporary / "traces.bin.zst", level, size)
    out.write(HEADER.pack(MAGIC, 3, width, len(order), total))
    out.write(struct.pack(f"<{len(order)}Q", *(ref.length for ref in order)))
    for ref in order:
        digest = hashlib.sha256()
        for block in ref.blocks():
            digest.update(block)
            out.write(block)
        if digest.hexdigest() != ref.sha256:
            raise RuntimeError(f"trace segment hash differs in {getattr(ref, 'path', 'memory')}")
    files["traces.bin.zst"] = out.close()
    files["tests.tsv.zst"] = compress(temporary / "tests.tsv.zst",
                                      _table(TEST_COLUMNS, ([row[c] for c in TEST_COLUMNS] for row in tests)))
    files["source_map.tsv.zst"] = compress(temporary / "source_map.tsv.zst", _table(MAP_COLUMNS, source_map))
    data = (json.dumps(fault, indent=1, ensure_ascii=False) + "\n").encode("utf-8")
    (temporary / "fault.json").write_bytes(data)
    files["fault.json"] = {"sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data), "raw_bytes": len(data)}
    available = fault["status"] != "unavailable"
    lengths = [ref.length for ref in order]
    payload = {
        "format": FORMAT, "format_version": 3, **manifest,
        "counts": {
            "tests": len(tests), "included": len(included),
            "fail": sum(r["status"] == "F" for r in included), "pass": sum(r["status"] == "T" for r in included),
            "cc": sum(r["cc"] == 1 for r in included) if available else None,
            "unique_traces": len(order), "unique_events": total,
            "events": sum(lengths[r["trace_index"]] for r in included),
            "max_len": max(lengths, default=0), "points": len(source_map),
        },
        "traces": {"encoding": "u16le" if width == 2 else "u32le", "zstd_level": level, "window_log": WINDOW_LOG},
        "files": files,
    }
    (temporary / "manifest.json").write_text(json.dumps(payload, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    if verify:
        verify(temporary)
    if destination.exists():
        shutil.rmtree(destination)
    os.replace(temporary, destination)
    return payload


def main(argv: list[str] | None = None) -> int:
    failed = 0
    for value in argv if argv is not None else sys.argv[1:]:
        try:
            data = Dataset(Path(value))
            print(f"OK {value} {json.dumps(data.manifest['counts'])}")
        except (DatasetError, KeyError, IndexError, TypeError, ValueError, struct.error) as error:
            failed = 1
            print(f"INVALID {value}: {error}")
    return failed


if __name__ == "__main__":
    raise SystemExit(main())
