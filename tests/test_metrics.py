"""Quick sanity checks for metric extractors.

Run with: python -m unittest discover tests
"""

import unittest

from ifcbench import metrics


def cube():
    """Unit cube at origin, closed manifold, genus 0."""
    verts = [
        0, 0, 0,  1, 0, 0,  1, 1, 0,  0, 1, 0,
        0, 0, 1,  1, 0, 1,  1, 1, 1,  0, 1, 1,
    ]
    faces = [
        0, 1, 2,  0, 2, 3,        # z = 0  (outward = -z, so wind CW from below)
        4, 6, 5,  4, 7, 6,        # z = 1
        0, 4, 5,  0, 5, 1,        # y = 0
        2, 6, 7,  2, 7, 3,        # y = 1
        1, 5, 6,  1, 6, 2,        # x = 1
        0, 3, 7,  0, 7, 4,        # x = 0
    ]
    return verts, faces


class CubeTests(unittest.TestCase):
    def setUp(self):
        self.verts, self.faces = cube()
        self.m = metrics.extract_all(self.verts, self.faces)

    def test_counts(self):
        self.assertEqual(self.m["n_verts"], 8)
        self.assertEqual(self.m["n_tris"], 12)
        self.assertEqual(self.m["n_edges"], 18)

    def test_topology(self):
        self.assertTrue(self.m["is_closed"])
        self.assertTrue(self.m["is_edge_manifold"])
        self.assertEqual(self.m["n_flipped_edges"], 0)
        self.assertEqual(self.m["euler_char"], 2)
        self.assertEqual(self.m["genus"], 0)

    def test_unwelded_vertices_still_close(self):
        verts = [c for i in range(len(self.faces)) for c in self.verts[3 * self.faces[i]:3 * self.faces[i] + 3]]
        m = metrics.extract_all(verts, list(range(len(self.faces))))
        self.assertEqual(m["n_verts"], 36)
        self.assertTrue(m["is_closed"])
        self.assertEqual(m["n_edges"], 18)
        self.assertEqual(m["euler_char"], 2)
        self.assertAlmostEqual(abs(m["volume"]), 1.0, places=9)

    def test_flipped_face_counts_its_edges(self):
        faces = self.faces[:-3] + [self.faces[-3], self.faces[-1], self.faces[-2]]
        m = metrics.extract_all(self.verts, faces)
        self.assertTrue(m["is_closed"])
        self.assertEqual(m["n_flipped_edges"], 3)

    def test_integrals(self):
        self.assertAlmostEqual(self.m["surface_area"], 6.0, places=9)
        self.assertAlmostEqual(abs(self.m["volume"]), 1.0, places=9)

    def test_bbox(self):
        self.assertEqual(self.m["bbox_min"], (0, 0, 0))
        self.assertEqual(self.m["bbox_max"], (1, 1, 1))

    def test_centroid(self):
        cx, cy, cz = self.m["centroid_mean"]
        self.assertAlmostEqual(cx, 0.5)
        self.assertAlmostEqual(cy, 0.5)
        self.assertAlmostEqual(cz, 0.5)

    def test_hash_stable_under_reordering(self):
        v2 = list(self.verts)
        # swap vertex 0 and vertex 7 — same point set, different order
        v2[0:3], v2[21:24] = self.verts[21:24], self.verts[0:3]
        h1 = metrics.hash_quantised_verts(self.verts)
        h2 = metrics.hash_quantised_verts(v2)
        self.assertEqual(h1, h2)


class OpenMeshTests(unittest.TestCase):
    def test_single_triangle(self):
        verts = [0, 0, 0,  1, 0, 0,  0, 1, 0]
        faces = [0, 1, 2]
        m = metrics.extract_all(verts, faces)
        self.assertEqual(m["n_verts"], 3)
        self.assertEqual(m["n_tris"], 1)
        self.assertEqual(m["n_edges"], 3)
        self.assertFalse(m["is_closed"])
        self.assertTrue(m["is_edge_manifold"])
        self.assertIsNone(m["genus"])
        self.assertIsNone(m["volume"])
        self.assertAlmostEqual(m["surface_area"], 0.5)


class EmptyTests(unittest.TestCase):
    def test_empty(self):
        m = metrics.extract_all([], [])
        self.assertEqual(m["n_verts"], 0)
        self.assertEqual(m["n_tris"], 0)
        self.assertIsNone(m["hash_quantised"])


if __name__ == "__main__":
    unittest.main()
