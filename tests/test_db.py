"""Sanity checks for DB helpers."""

from __future__ import annotations

import sqlite3
import unittest

from ifcbench import db


class DeleteRunTests(unittest.TestCase):
    def test_delete_run_removes_dependent_rows(self):
        conn = sqlite3.connect(":memory:")
        conn.executescript(db.SCHEMA)
        model_id = db.upsert_model(conn, "foo.ifc", None, 123, "IFC4")
        run_id = db.insert_run(
            conn,
            label="run-a",
            env_label="env-a",
            kernel="opencascade",
            settings={},
            num_threads=1,
            ios_version="0.8.5",
            host="host-a",
            started_at_ns=1,
        )
        conn.execute(
            """INSERT INTO model_runs
               (run_id, model_id, init_ok, init_time_ns, total_time_ns,
                element_count, failure_count, fatal_stage, fatal_msg)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (run_id, model_id, 1, 1, 2, 1, 0, None, None),
        )
        conn.execute(
            """INSERT INTO elements
               (run_id, model_id, express_id, ifc_type, guid,
                n_verts, n_tris, n_edges, n_meshes,
                is_closed, is_edge_manifold, euler_char, genus,
                surface_area, volume,
                bbox_min_x, bbox_min_y, bbox_min_z,
                bbox_max_x, bbox_max_y, bbox_max_z,
                centroid_mean_x, centroid_mean_y, centroid_mean_z,
                centroid_area_x, centroid_area_y, centroid_area_z,
                hash_quantised, time_ns, error)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                run_id, model_id, 42, "IfcWall", "guid-a",
                8, 12, 18, 1,
                1, 1, 2, 0,
                6.0, 1.0,
                0.0, 0.0, 0.0,
                1.0, 1.0, 1.0,
                0.5, 0.5, 0.5,
                0.5, 0.5, 0.5,
                None, 1234, None,
            ),
        )
        conn.commit()

        self.assertTrue(db.delete_run(conn, run_id))
        self.assertEqual(
            conn.execute("SELECT COUNT(*) FROM runs WHERE run_id = ?", (run_id,)).fetchone()[0],
            0,
        )
        self.assertEqual(
            conn.execute("SELECT COUNT(*) FROM model_runs WHERE run_id = ?", (run_id,)).fetchone()[0],
            0,
        )
        self.assertEqual(
            conn.execute("SELECT COUNT(*) FROM elements WHERE run_id = ?", (run_id,)).fetchone()[0],
            0,
        )
        self.assertEqual(
            conn.execute("SELECT COUNT(*) FROM models WHERE model_id = ?", (model_id,)).fetchone()[0],
            1,
        )
        self.assertFalse(db.delete_run(conn, run_id))
        conn.close()


class FailureSummaryTests(unittest.TestCase):
    def test_failure_summary_groups_expected_rows(self):
        conn = sqlite3.connect(":memory:")
        conn.executescript(db.SCHEMA)
        model_a = db.upsert_model(conn, "a.ifc", None, 123, "IFC4")
        model_b = db.upsert_model(conn, "b.ifc", None, 456, "IFC4")
        run_id = db.insert_run(
            conn,
            label="run-a",
            env_label="env-a",
            kernel="opencascade",
            settings={},
            num_threads=1,
            ios_version="0.8.5",
            host="host-a",
            started_at_ns=1,
        )
        conn.execute(
            """INSERT INTO model_runs
               (run_id, model_id, init_ok, init_time_ns, total_time_ns,
                element_count, failure_count, fatal_stage, fatal_msg)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (run_id, model_a, 0, 1, 2, 0, 0, "open_ifc", "bad file"),
        )
        conn.execute(
            """INSERT INTO model_runs
               (run_id, model_id, init_ok, init_time_ns, total_time_ns,
                element_count, failure_count, fatal_stage, fatal_msg)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (run_id, model_b, 1, 1, 2, 3, 3, None, None),
        )
        conn.executemany(
            """INSERT INTO elements
               (run_id, model_id, express_id, ifc_type, guid,
                n_verts, n_tris, n_edges, n_meshes,
                is_closed, is_edge_manifold, euler_char, genus,
                surface_area, volume,
                bbox_min_x, bbox_min_y, bbox_min_z,
                bbox_max_x, bbox_max_y, bbox_max_z,
                centroid_mean_x, centroid_mean_y, centroid_mean_z,
                centroid_area_x, centroid_area_y, centroid_area_z,
                hash_quantised, time_ns, error)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            [
                (
                    run_id, model_b, 10, "IfcWall", "guid-1",
                    0, 0, 0, 0,
                    None, None, None, None,
                    None, None,
                    None, None, None,
                    None, None, None,
                    None, None, None,
                    None, None, None,
                    None, None, "no_verts",
                ),
                (
                    run_id, model_b, 11, "IfcDoor", "guid-2",
                    None, None, None, None,
                    None, None, None, None,
                    None, None,
                    None, None, None,
                    None, None, None,
                    None, None, None,
                    None, None, None,
                    None, None, "metric_failed: boom",
                ),
                (
                    run_id, model_b, 12, "IfcWindow", "guid-3",
                    None, None, None, None,
                    None, None, None, None,
                    None, None,
                    None, None, None,
                    None, None, None,
                    None, None, None,
                    None, None, None,
                    None, None, "no_verts",
                ),
            ],
        )
        conn.commit()

        summary = db.failure_summary(conn, run_id, limit=5)
        self.assertEqual(summary["fatal_rows"], [("a.ifc", "open_ifc", "bad file")])
        self.assertEqual(summary["error_counts"], [("no_verts", 2), ("metric_failed: boom", 1)])
        self.assertEqual(summary["worst_models"], [("b.ifc", 3)])
        self.assertEqual(len(summary["sample_elements"]), 3)
        self.assertTrue(db.run_exists(conn, run_id))
        self.assertFalse(db.run_exists(conn, run_id + 1))
        conn.close()

    def test_compare_runs_reports_metric_families(self):
        conn = sqlite3.connect(":memory:")
        conn.executescript(db.SCHEMA)
        model_id = db.upsert_model(conn, "a.ifc", None, 123, "IFC4")
        baseline = db.insert_run(
            conn,
            label="baseline",
            env_label="env-a",
            kernel="opencascade",
            settings={},
            num_threads=1,
            ios_version="0.8.5",
            host="host-a",
            started_at_ns=1,
        )
        subject = db.insert_run(
            conn,
            label="subject",
            env_label="env-a",
            kernel="opencascade",
            settings={},
            num_threads=1,
            ios_version="0.8.5",
            host="host-a",
            started_at_ns=2,
        )
        conn.executemany(
            """INSERT INTO elements
               (run_id, model_id, express_id, ifc_type, guid,
                n_verts, n_tris, n_edges, n_meshes,
                is_closed, is_edge_manifold, euler_char, genus,
                surface_area, volume,
                bbox_min_x, bbox_min_y, bbox_min_z,
                bbox_max_x, bbox_max_y, bbox_max_z,
                centroid_mean_x, centroid_mean_y, centroid_mean_z,
                centroid_area_x, centroid_area_y, centroid_area_z,
                hash_quantised, time_ns, error)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            [
                (baseline, model_id, 1, "IfcWall", "g1", 8, 12, 18, 1, 1, 1, 2, 0, 6.0, 1.0, 0, 0, 0, 1, 1, 1, 0.5, 0.5, 0.5, 0.5, 0.5, 0.5, b"a" * 16, 1, None),
                (baseline, model_id, 2, "IfcDoor", "g2", 0, 0, 0, 0, None, None, None, None, None, None, None, None, None, None, None, None, None, None, None, None, None, None, None, 1, "no_verts"),
                (baseline, model_id, 4, "IfcSlab", "g4", 6, 8, 12, 2, 1, 1, 2, 0, 4.0, 0.8, 0, 0, 0, 2, 2, 0.5, 1.0, 1.0, 0.25, 0.8, 0.8, 0.2, b"d" * 16, 1, None),
                (baseline, model_id, 5, "IfcBeam", "g5", 10, 16, 24, 1, 1, 1, 2, 0, 9.0, 2.5, 1, 1, 1, 3, 4, 5, 2.0, 2.5, 3.0, 2.1, 2.6, 3.1, b"e" * 16, 1, None),
                (baseline, model_id, 6, "IfcColumn", "g6", 12, 20, 30, 1, 1, 1, 2, 0, 12.0, 4.0, 10.0, 20.0, 30.0, 11.0, 21.0, 31.0, 10.5, 20.5, 30.5, 10.6, 20.6, 30.6, b"f" * 16, 1, None),
                (baseline, model_id, 7, "IfcRailing", "g7", 20, 30, 40, 1, 0, 0, 10, None, 15.0, None, 0, 0, 0, 5, 5, 5, 2.0, 2.0, 2.0, 2.0, 2.0, 2.0, b"g" * 16, 1, None),
                (subject, model_id, 1, "IfcWall", "g1", 9, 14, 20, 1, 0, 1, 3, None, 7.0, 1.2, 0, 0, 0, 1, 1, 1, 0.5, 0.5, 0.5, 0.5, 0.5, 0.5, b"b" * 16, 1, None),
                (subject, model_id, 2, "IfcDoor", "g2", 0, 0, 0, 0, None, None, None, None, None, None, None, None, None, None, None, None, None, None, None, None, None, None, None, 1, "metric_failed: boom"),
                (subject, model_id, 3, "IfcWindow", "g3", 3, 1, 3, 1, 0, 1, 1, None, 0.5, None, 0, 0, 0, 1, 1, 0, 0.3, 0.3, 0.0, 0.3, 0.3, 0.0, b"c" * 16, 1, None),
                (subject, model_id, 4, "IfcSlab", "g4", 6, 8, 12, 2, 1, 1, 2, 0, 4.0, 0.8, 0, 0, 0, 2.5, 2, 0.5, 1.1, 1.0, 0.25, 0.8, 0.9, 0.2, b"d" * 16, 1, None),
                (subject, model_id, 5, "IfcBeam", "g5", 10, 16, 24, 1, 1, 1, 2, 0, 9.5, 3.0, 1, 1, 1, 3, 4, 5, 2.0, 2.5, 3.0, 2.1, 2.6, 3.1, b"e" * 16, 1, None),
                (subject, model_id, 6, "IfcColumn", "g6", 12, 20, 30, 1, 1, 1, 2, 0, 12.0 + 1e-12, 4.0 + 1e-12, 10.0 + 1e-12, 20.0, 30.0, 11.0, 21.0, 31.0, 10.5, 20.5 + 1e-12, 30.5, 10.6, 20.6, 30.6 + 1e-12, b"f" * 16, 1, None),
                (subject, model_id, 7, "IfcRailing", "g7", 20, 30, 40, 1, 0, 0, 14, None, 15.0, None, 0, 0, 0, 5, 5, 5, 2.0, 2.0, 2.0, 2.0, 2.0, 2.0, b"g" * 16, 1, None),
            ],
        )
        conn.commit()

        summary = db.compare_runs(conn, baseline, subject, limit=10)
        self.assertEqual(summary["missing_in_subject"], [])
        self.assertEqual(summary["new_in_subject"], [("a.ifc", 3, "IfcWindow")])
        self.assertEqual(summary["no_verts_changed"], [("a.ifc", 2, "IfcDoor", "no_verts", "metric_failed: boom")])
        self.assertEqual(summary["error_changed"], [])
        self.assertEqual(len(summary["hash_changed"]), 1)
        self.assertEqual(summary["hash_changed"][0][0:3], ("a.ifc", 1, "IfcWall"))
        self.assertEqual(len(summary["bbox_changed"]), 1)
        self.assertEqual(summary["bbox_changed"][0][0:3], ("a.ifc", 4, "IfcSlab"))
        self.assertEqual(len(summary["centroid_changed"]), 1)
        self.assertEqual(summary["centroid_changed"][0][0:3], ("a.ifc", 4, "IfcSlab"))
        self.assertEqual(len(summary["totals_changed"]), 1)
        self.assertEqual(summary["totals_changed"][0][0:3], ("a.ifc", 1, "IfcWall"))
        self.assertEqual(summary["volume_changed"], [("a.ifc", 5, "IfcBeam", 2.5, 3.0), ("a.ifc", 1, "IfcWall", 1.0, 1.2)])
        self.assertEqual(summary["surface_area_changed"], [("a.ifc", 5, "IfcBeam", 9.0, 9.5), ("a.ifc", 1, "IfcWall", 6.0, 7.0)])
        self.assertEqual(len(summary["features_changed"]), 1)
        self.assertEqual(summary["features_changed"][0][0:3], ("a.ifc", 1, "IfcWall"))
        self.assertNotIn(("a.ifc", 6, "IfcColumn", 4.0, 4.0 + 1e-12), summary["volume_changed"])
        self.assertNotIn(("a.ifc", 6, "IfcColumn", 12.0, 12.0 + 1e-12), summary["surface_area_changed"])

        strict = db.compare_runs(
            conn, baseline, subject, limit=10,
            bbox_tol=0.0, centroid_tol=0.0, area_tol=0.0, volume_tol=0.0,
        )
        self.assertEqual(len(strict["bbox_changed"]), 2)
        self.assertEqual(len(strict["centroid_changed"]), 2)
        self.assertEqual(
            strict["volume_changed"],
            [("a.ifc", 5, "IfcBeam", 2.5, 3.0), ("a.ifc", 6, "IfcColumn", 4.0, 4.000000000001), ("a.ifc", 1, "IfcWall", 1.0, 1.2)],
        )
        self.assertEqual(
            strict["surface_area_changed"],
            [("a.ifc", 5, "IfcBeam", 9.0, 9.5), ("a.ifc", 6, "IfcColumn", 12.0, 12.000000000001), ("a.ifc", 1, "IfcWall", 6.0, 7.0)],
        )

        filtered = db.compare_runs(conn, baseline, subject, limit=10, model_filter="zzz")
        self.assertEqual(filtered["missing_in_subject"], [])
        self.assertEqual(filtered["new_in_subject"], [])
        self.assertEqual(filtered["no_verts_changed"], [])
        self.assertEqual(filtered["error_changed"], [])
        self.assertEqual(filtered["hash_changed"], [])
        self.assertEqual(filtered["bbox_changed"], [])
        self.assertEqual(filtered["centroid_changed"], [])
        self.assertEqual(filtered["totals_changed"], [])
        self.assertEqual(filtered["volume_changed"], [])
        self.assertEqual(filtered["surface_area_changed"], [])
        self.assertEqual(filtered["features_changed"], [])

        filtered = db.compare_runs(conn, baseline, subject, limit=10, model_filter="a.ifc")
        self.assertEqual(filtered["new_in_subject"], [("a.ifc", 3, "IfcWindow")])

        model_summary = db.compare_run_model_summary(conn, baseline, subject, limit=10)
        self.assertEqual(len(model_summary), 1)
        self.assertEqual(model_summary[0]["file"], "a.ifc")
        self.assertEqual(model_summary[0]["new_in_subject"], 1)
        self.assertEqual(model_summary[0]["no_verts_changed"], 1)
        self.assertEqual(model_summary[0]["hash_changed"], 1)
        self.assertEqual(model_summary[0]["bbox_changed"], 1)
        self.assertEqual(model_summary[0]["centroid_changed"], 1)
        self.assertEqual(model_summary[0]["totals_changed"], 1)
        self.assertEqual(model_summary[0]["volume_changed"], 2)
        self.assertEqual(model_summary[0]["surface_area_changed"], 2)
        self.assertEqual(model_summary[0]["features_changed"], 1)
        conn.close()

    def test_find_matching_runs_and_run_model_ids(self):
        conn = sqlite3.connect(":memory:")
        conn.executescript(db.SCHEMA)
        model_a = db.upsert_model(conn, "a.ifc", None, 1, "IFC4")
        model_b = db.upsert_model(conn, "b.ifc", None, 1, "IFC4")

        run_a = db.insert_run(
            conn,
            label="opencascade",
            env_label="env-a",
            kernel="opencascade",
            settings={"use-world-coords": True, "x": 1},
            num_threads=4,
            ios_version="0.8.5",
            host="host-a",
            started_at_ns=1,
        )
        run_b = db.insert_run(
            conn,
            label="opencascade",
            env_label="env-a",
            kernel="opencascade",
            settings={"x": 1, "use-world-coords": True},
            num_threads=4,
            ios_version="0.8.5",
            host="host-a",
            started_at_ns=2,
        )
        run_c = db.insert_run(
            conn,
            label="opencascade",
            env_label="env-b",
            kernel="opencascade",
            settings={"x": 1, "use-world-coords": True},
            num_threads=4,
            ios_version="0.8.5",
            host="host-a",
            started_at_ns=3,
        )

        conn.executemany(
            """INSERT INTO model_runs
               (run_id, model_id, init_ok, init_time_ns, total_time_ns,
                element_count, failure_count, fatal_stage, fatal_msg)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            [
                (run_b, model_a, 1, 1, 2, 1, 0, None, None),
                (run_b, model_b, 1, 1, 2, 1, 0, None, None),
            ],
        )
        conn.commit()

        matches = db.find_matching_runs(
            conn,
            label="opencascade",
            env_label="env-a",
            kernel="opencascade",
            settings={"use-world-coords": True, "x": 1},
            num_threads=4,
        )
        self.assertEqual(matches, [run_b, run_a])
        self.assertEqual(db.run_model_ids(conn, run_b), {model_a, model_b})
        self.assertEqual(db.run_model_ids(conn, run_c), set())
        conn.close()


if __name__ == "__main__":
    unittest.main()
