"""The runner's results become a valid efl-dataset-v3 directory (siemens_dataset.py)."""

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import dataset_v3  # noqa: E402
import siemens_dataset as sd  # noqa: E402


def _points(n):
    return [SimpleNamespace(marker=i, file_name="p.c", line=10 * i, col=1, func="main", kind="Stmt")
            for i in range(n, 0, -1)]


def _result(test_id, status, ids, *, timed_out=0):
    return {"test_id": test_id, "raw_line": f"-x\tin{test_id}", "tag_strict": status, "timed_out": timed_out,
            "return_code": 0, "trace_ids": [str(i) for i in ids]}


CHANGES = [
    {"type": "replace", "file": "p.c", "header": False, "reference_lines": [20], "faulty_lines": [20],
     "fault_mapping": "exact_line", "fault_predicate_ids": [2]},
    {"type": "delete", "file": "p.c", "header": False, "reference_lines": [41, 42], "faulty_lines": [39],
     "fault_mapping": "nearest_fallback", "fault_predicate_ids": [4]},
    {"type": "insert", "file": "p.c", "header": False, "reference_lines": [], "faulty_lines": [1],
     "fault_mapping": "cosmetic", "fault_predicate_ids": []},
]


@unittest.skipUnless(shutil.which("zstd"), "the writer needs the zstd program")
class DatasetV3Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def _write(self, results, changes):
        return sd.write_version(
            self.root / "siemens" / "p" / "v3" / "full", suite="Siemens", program="p", version=3,
            results=results, source_map=sd.source_map_rows(_points(5), "p.c"), changes=changes,
            instrumenter_version="9.9.9", toolchain={"engine": "test"}, inputs={}, code_digest="0" * 64)

    def test_rows_labels_and_dedup(self):
        results = [
            _result(1, "T", [1, 2, 3]), _result(2, "F", [1, 2, 3]), _result(5, "T", [1, 3]),
            _result(6, "T", [1, 4]), _result(7, "F", [1], timed_out=1), _result(9, "T", []),
        ]
        manifest = self._write(results, CHANGES)
        data = dataset_v3.Dataset(self.root / "siemens" / "p" / "v3" / "full")
        self.assertEqual(manifest["counts"]["unique_traces"], 3)
        self.assertEqual(manifest["completeness"]["excluded_by_reason"], {"timeout": 1, "empty_trace": 1})
        rows = {t.test_id: t for t in data.tests}
        self.assertEqual(list(rows), ["T1", "T2", "T5", "T6", "T7", "T9"])
        self.assertEqual(rows["T1"].name, "-x in1")
        self.assertEqual((rows["T1"].cc, rows["T1"].locations), (1, (0,)))
        self.assertEqual((rows["T6"].cc, rows["T6"].locations), (1, (1,)))
        self.assertEqual(rows["T5"].cc, 0)
        self.assertEqual((rows["T7"].status, rows["T7"].included, rows["T7"].reason), ("U", False, "timeout"))
        self.assertEqual((rows["T9"].included, rows["T9"].reason), (False, "empty_trace"))
        self.assertEqual(rows["T1"].trace_index, rows["T2"].trace_index)
        fault = data.fault
        self.assertEqual(fault["status"], "ok")
        self.assertEqual(fault["fault_kind"], "mixed")
        self.assertEqual(fault["fault_point_ids"], [2, 4])
        kinds = [(l["kind"], l["status"], l["buggy_lines"], l["fixed_lines"]) for l in fault["locations"]]
        self.assertEqual(kinds, [("replacement", "mapped", [20, 20], [20, 20]),
                                 ("omission", "mapped", None, [41, 42]),
                                 ("deletion", "no_code", [1, 1], None)])
        self.assertEqual(fault["locations"][1]["lines"][0]["line"], 39)
        self.assertEqual([r[0] for r in data.source_map], ["1", "2", "3", "4", "5"])
        self.assertEqual(data.manifest["benchmark"]["bug"], "3")

    def test_header_only_change_is_unavailable(self):
        header = [{"type": "replace", "file": "p.h", "header": True, "reference_lines": [5], "faulty_lines": [5],
                   "fault_mapping": "header", "fault_predicate_ids": []}]
        manifest = self._write([_result(1, "F", [1]), _result(2, "T", [1, 2])], header)
        self.assertEqual(manifest["labels"]["status"], "unavailable")
        self.assertIsNone(manifest["counts"]["cc"])
        data = dataset_v3.Dataset(self.root / "siemens" / "p" / "v3" / "full")
        self.assertEqual({t.cc for t in data.tests}, {-1})
        self.assertEqual(data.fault["locations"][0]["status"], "unmapped")

    def test_header_with_mapped_change_is_partial(self):
        changes = CHANGES[:1] + [{"type": "replace", "file": "p.h", "header": True, "reference_lines": [5],
                                  "faulty_lines": [5], "fault_mapping": "header", "fault_predicate_ids": []}]
        manifest = self._write([_result(1, "F", [1, 2]), _result(2, "T", [1])], changes)
        self.assertEqual(manifest["labels"]["status"], "partial")
        self.assertTrue(manifest["labels"]["reason"].startswith("location 1: header"))

    def test_no_failing_test_status(self):
        manifest = self._write([_result(1, "T", [1, 2])], CHANGES)
        self.assertEqual(manifest["status"], "no_failing_test")

    def test_provenance_listing(self):
        (self.root / "in").mkdir()
        (self.root / "in" / "a").write_text("1")
        (self.root / "u").write_text("x < a\n")
        entry, listing = sd.input_provenance(self.root, self.root / "u", [self.root / "in" / "a"] * 2,
                                             {"faulty/p.c": self.root / "u"})
        self.assertEqual(entry["test_files"], 1)
        self.assertEqual(listing[0][1], "in/a")
        self.assertEqual(json.loads(json.dumps(entry))["universe"]["path"], "u")

    def test_code_digest_covers_vendored_spec(self):
        self.assertIn("dataset_v3.py", sd.CODE_FILES)
        self.assertEqual(len(sd.code_sha256()), 64)


if __name__ == "__main__":
    unittest.main()
