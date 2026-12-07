"""Detectors are exercised through the public flow: ingest probe JSONL into a
temporary DB, run the detectors, read the findings back."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from ifcbench import db, detect, metrics, runner


def cube(origin=(0.0, 0.0, 0.0), size=1.0, inverted=False):
    """Closed, consistently wound unit cube as flat verts/faces lists."""
    x, y, z = origin
    s = size
    pts = [(x, y, z), (x + s, y, z), (x + s, y + s, z), (x, y + s, z),
           (x, y, z + s), (x + s, y, z + s), (x + s, y + s, z + s), (x, y + s, z + s)]
    quads = [(0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)]
    faces = []
    for a, b, c, d in quads:
        faces += [a, b, c, a, c, d]
    if inverted:
        faces = [faces[i + j] for i in range(0, len(faces), 3) for j in (0, 2, 1)]
    return [c for p in pts for c in p], faces


def element_record(express_id, ifc_type, verts, faces, error=None):
    m = metrics.extract_all(verts, faces)
    rec = {"kind": "element", "express_id": express_id, "ifc_type": ifc_type, "guid": f"g{express_id}",
           "time_ns": None, "error": error}
    rec.update({k: m[k] for k in ("n_verts", "n_tris", "n_edges", "is_closed", "is_edge_manifold",
                                  "n_flipped_edges", "euler_char", "genus", "surface_area", "volume", "bbox_min", "bbox_max",
                                  "centroid_mean", "centroid_area", "hash_quantised")})
    return rec


def product_record(express_id, ifc_type, n_openings=0, quantities=None, author=None, identifiers=("Body",)):
    return {"kind": "product", "express_id": express_id, "ifc_type": ifc_type, "guid": f"g{express_id}",
            "rep_identifiers": list(identifiers), "n_openings": n_openings,
            "quantities": quantities or {}, "qto_author": author}


class DetectorHarness(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = db.connect(Path(self.tmp.name) / "t.sqlite")

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def ingest(self, file, records, exit_info=None, label="detect", settings=None):
        run_id = db.insert_run(self.conn, label=label, env_label="e", kernel="opencascade",
                               settings=settings or {}, num_threads=1, ios_version="t",
                               host="h", started_at_ns=0, exclude=[])
        model_id = db.upsert_model(self.conn, file, None, 0, "IFC4")
        path = Path(self.tmp.name) / f"{run_id}.jsonl"
        with path.open("w") as f:
            for rec in records:
                f.write(json.dumps(rec, default=lambda b: b.hex()) + "\n")
        db.ingest_jsonl(self.conn, run_id, model_id, path, exit_info)
        return run_id

    def findings(self, run_id, detector=None):
        return db.findings_for_run(self.conn, run_id, detector)


class CrashTests(DetectorHarness):
    def test_segfaulted_probe_becomes_crash_finding(self):
        v, f = cube()
        run_id = self.ingest("12--wall--segfault.ifc",
                             [product_record(1, "IfcWall"), element_record(1, "IfcWall", v, f)],
                             exit_info={"exit_kind": "segfault", "exit_code": -11, "wall_ns": 5})
        detect.run_detectors(self.conn, run_id)
        crash = self.findings(run_id, "crash")
        self.assertEqual(len(crash), 1)
        self.assertIn("segfault", crash[0]["detail"])
        self.assertIn("last_element=#1", crash[0]["detail"])
        self.assertEqual(self.findings(run_id, "no_geometry"), [])

    def test_timeout_scores_against_timeout_tag(self):
        run_id = self.ingest("9--beam--timeout.ifc_", [product_record(1, "IfcBeam")],
                             exit_info={"exit_kind": "timeout", "exit_code": None, "wall_ns": 1})
        detect.run_detectors(self.conn, run_id)
        report = detect.evaluate(self.conn, run_id)
        self.assertEqual(report["per_tag"]["timeout"], {"tagged": 1, "detected": 1})


class NoGeometryTests(DetectorHarness):
    def test_body_product_without_shape_is_flagged_but_axis_only_is_not(self):
        v, f = cube()
        run_id = self.ingest("5--wall--no-geometry.ifc", [
            product_record(1, "IfcWall"),
            product_record(2, "IfcWall", identifiers=("Axis",)),
            product_record(3, "IfcOpeningElement"),
            product_record(4, "IfcSlab"),
            element_record(4, "IfcSlab", v, f),
            {"kind": "summary", "init_ok": True, "init_time_ns": 0, "total_time_ns": 0,
             "element_count": 1, "failure_count": 0},
        ], exit_info={"exit_kind": "ok", "exit_code": 0, "wall_ns": 1})
        detect.run_detectors(self.conn, run_id)
        flagged = [r["express_id"] for r in self.findings(run_id, "no_geometry")]
        self.assertEqual(flagged, [1])


class MeshInvariantTests(DetectorHarness):
    def test_inverted_cube_is_an_error_and_open_mesh_only_info(self):
        v, f = cube(inverted=True)
        ov, of = cube()
        open_faces = of[:-6]  # drop one quad -> boundary edges
        run_id = self.ingest("7--wall--wrong-geometry.ifc", [
            product_record(1, "IfcWall"), element_record(1, "IfcWall", v, f),
            product_record(2, "IfcWall"), element_record(2, "IfcWall", ov, open_faces),
        ], exit_info={"exit_kind": "ok", "exit_code": 0, "wall_ns": 1})
        detect.run_detectors(self.conn, run_id)
        by_id = {r["express_id"]: r for r in self.findings(run_id, "mesh_invariant")}
        self.assertEqual(by_id[1]["severity"], "error")
        self.assertLess(by_id[1]["measured"], 0)
        self.assertEqual(by_id[2]["severity"], "info")

    def test_one_flipped_face_is_an_error_even_though_the_mesh_is_closed(self):
        v, f = cube()
        f = f[:-6] + [f[i + j] for i in range(len(f) - 6, len(f), 3) for j in (0, 2, 1)]
        run_id = self.ingest("726--reinforcingBar--segfault--5--augmented.ifc", [
            product_record(1, "IfcReinforcingBar"), element_record(1, "IfcReinforcingBar", v, f),
        ], exit_info={"exit_kind": "ok", "exit_code": 0, "wall_ns": 1})
        detect.run_detectors(self.conn, run_id)
        (row,) = self.findings(run_id, "mesh_invariant")
        self.assertEqual(row["severity"], "error")
        self.assertEqual(row["measured"], 4)


class QuantityTests(DetectorHarness):
    def test_ifcopenshell_authored_volume_mismatch_is_error(self):
        v, f = cube()
        run_id = self.ingest("1948--wall--wrong-geometry--augmented.ifc", [
            product_record(1, "IfcWall", quantities={"Volume": 2.0, "Total Surface Area": 6.0}, author="IfcOpenShell"),
            element_record(1, "IfcWall", v, f),
            product_record(2, "IfcWall", quantities={"Volume": 1.0, "Total Surface Area": 6.0}, author="IfcOpenShell"),
            element_record(2, "IfcWall", v, f),
        ], exit_info={"exit_kind": "ok", "exit_code": 0, "wall_ns": 1})
        detect.run_detectors(self.conn, run_id)
        rows = self.findings(run_id, "quantity_mismatch")
        self.assertEqual([(r["express_id"], r["severity"]) for r in rows], [(1, "error")])
        self.assertAlmostEqual(rows[0]["measured"], 1.0)
        self.assertAlmostEqual(rows[0]["expected"], 2.0)
        report = detect.evaluate(self.conn, run_id)
        self.assertEqual(report["per_tag"]["wrong-geometry"], {"tagged": 1, "detected": 1})

    def test_ifcopenshell_volume_check_is_one_sided(self):
        v, f = cube()
        # The cube measures 1.0; an exact value of 1.03 is a 3 % tessellation
        # shortfall (allowed at the default angular deflection), 0.97 is a 3 %
        # excess, which an inscribed mesh can never have.
        run_id = self.ingest("one-sided.ifc", [
            product_record(1, "IfcReinforcingBar", quantities={"Volume": 1.03}, author="IfcOpenShell"),
            element_record(1, "IfcReinforcingBar", v, f),
            product_record(2, "IfcReinforcingBar", quantities={"Volume": 0.97}, author="IfcOpenShell"),
            element_record(2, "IfcReinforcingBar", v, f),
            product_record(3, "IfcReinforcingBar", quantities={"Volume": 1.12}, author="IfcOpenShell"),
            element_record(3, "IfcReinforcingBar", v, f),
        ], exit_info={"exit_kind": "ok", "exit_code": 0, "wall_ns": 1})
        detect.run_detectors(self.conn, run_id)
        rows = self.findings(run_id, "quantity_mismatch")
        self.assertEqual([r["express_id"] for r in rows], [2, 3])

    def test_tessellation_deficit_follows_angular_deflection(self):
        volume, area = detect.tessellation_deficit(0.5)
        self.assertAlmostEqual(volume, 0.0756, places=3)
        self.assertAlmostEqual(area, 0.0193, places=3)
        self.assertLess(detect.tessellation_deficit(0.1)[0], 0.01)

    def test_vendor_quantity_within_five_percent_is_quiet(self):
        v, f = cube()
        run_id = self.ingest("vendor.ifc", [
            product_record(1, "IfcWall", quantities={"NetVolume": 1.03}, author="Autodesk"),
            element_record(1, "IfcWall", v, f),
        ], exit_info={"exit_kind": "ok", "exit_code": 0, "wall_ns": 1})
        detect.run_detectors(self.conn, run_id)
        self.assertEqual(self.findings(run_id, "quantity_mismatch"), [])


class MissingSubtractionTests(DetectorHarness):
    def test_identical_volume_with_and_without_subtraction_is_flagged(self):
        v, f = cube()
        base = [product_record(1, "IfcWall", n_openings=1), element_record(1, "IfcWall", v, f),
                product_record(2, "IfcWall", n_openings=1), element_record(2, "IfcWall", v, f)]
        run_id = self.ingest("1077--wall--missingSubtraction.ifc", base,
                             exit_info={"exit_kind": "ok", "exit_code": 0, "wall_ns": 1})
        hv, hf = cube(size=1.1)  # element 2 grows when subtraction is disabled
        nosub = [product_record(1, "IfcWall", n_openings=1), element_record(1, "IfcWall", v, f),
                 product_record(2, "IfcWall", n_openings=1), element_record(2, "IfcWall", hv, hf)]
        nosub_id = self.ingest("1077--wall--missingSubtraction.ifc", nosub, label="nosub",
                               settings={"disable-opening-subtractions": True},
                               exit_info={"exit_kind": "ok", "exit_code": 0, "wall_ns": 1})
        detect.run_detectors(self.conn, run_id, nosub_id)
        rows = self.findings(run_id, "missing_subtraction")
        self.assertEqual([r["express_id"] for r in rows], [1])
        report = detect.evaluate(self.conn, run_id)
        self.assertEqual(report["per_tag"]["missing-subtraction"], {"tagged": 1, "detected": 1})

    def test_mesh_matching_gross_volume_needs_no_second_run(self):
        v, f = cube()
        run_id = self.ingest("w.ifc", [
            product_record(1, "IfcWall", n_openings=2, quantities={"GrossVolume": 1.0, "NetVolume": 0.7},
                           author="Graphisoft"),
            element_record(1, "IfcWall", v, f),
        ], exit_info={"exit_kind": "ok", "exit_code": 0, "wall_ns": 1})
        detect.run_detectors(self.conn, run_id)
        rows = self.findings(run_id, "missing_subtraction")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["severity"], "error")


class TagParsingTests(unittest.TestCase):
    def test_tags_from_corpus_names(self):
        self.assertEqual(detect.tags_from_name("1077--wall--missingSubtraction--augmented.ifc"),
                         {"missing-subtraction"})
        self.assertEqual(detect.tags_from_name("sub/342--beam--segfault.ifc"), {"segfault"})
        self.assertEqual(detect.tags_from_name("380--wall--missing-subtraction--2.ifc"),
                         {"missing-subtraction"})
        self.assertEqual(detect.tags_from_name("1005--reinforcingBar--outOfMemory--augmented.ifc"),
                         {"outofmemory"})
        self.assertEqual(detect.tags_from_name("1019-column.ifc"), set())
        self.assertEqual(detect.tags_from_name("x--beam--timeout--augmented--.ifc_"), {"timeout"})


class MatrixTests(DetectorHarness):
    def test_rows_are_classified_oldest_first(self):
        v, f = cube()
        crash = {"exit_kind": "segfault", "exit_code": -11, "wall_ns": 1}
        ok = {"exit_kind": "ok", "exit_code": 0, "wall_ns": 1}
        old = self.ingest("a--wall--segfault.ifc", [product_record(1, "IfcWall")], exit_info=crash, label="old")
        new = self.ingest("a--wall--segfault.ifc", [product_record(1, "IfcWall"), element_record(1, "IfcWall", v, f)],
                          exit_info=ok, label="new")
        detect.run_detectors(self.conn, old)
        detect.run_detectors(self.conn, new)
        report = detect.matrix(self.conn, [old, new])
        self.assertEqual(report["files"][0]["fired"], [{"crash"}, set()])
        self.assertEqual(detect.classify_row(report["files"][0]["fired"]), "resolved")
        self.assertEqual(detect.classify_row([set(), {"crash"}]), "regressed")
        self.assertEqual(detect.classify_row([{"crash"}, {"no_geometry"}]), "persistent")
        self.assertEqual(detect.classify_row([set(), set()]), "clean")
        self.assertEqual(detect.classify_row([set(), {"crash"}, set()]), "resolved")
        self.assertEqual(detect.classify_row([set(), {"crash"}, {"crash"}]), "regressed")


class ExitClassificationTests(unittest.TestCase):
    def test_signals_and_timeouts(self):
        self.assertEqual(runner.classify_exit(0, False), "ok")
        self.assertEqual(runner.classify_exit(-11, False), "segfault")
        self.assertEqual(runner.classify_exit(-6, False), "abort")
        self.assertEqual(runner.classify_exit(137, False), "killed")
        self.assertEqual(runner.classify_exit(2, False), "fatal")
        self.assertEqual(runner.classify_exit(None, True), "timeout")
        self.assertEqual(runner.classify_exit(1, False), "exit1")


if __name__ == "__main__":
    unittest.main()


def test_settings_from_name_reads_the_reorient_shells_suffix():
    from ifcbench.detect import settings_from_name

    assert settings_from_name("ifcopenshell-files/418--walls--segfault--reorient-shells.ifc") == {"reorient-shells": True}
    assert settings_from_name("ifcopenshell-files/418--walls--segfault.ifc") == {}
    assert settings_from_name("ifcopenshell-files/8140--covering--missing-subtractions.ifc") == {}
