"""Regression checks for the bundled Tripo character without a Qt context."""
from pathlib import Path
import unittest

import numpy as np

from src.fbx_loader import load_fbx_model
from src.physics import CompanionAnimator


class CharacterTests(unittest.TestCase):
    def test_sleeve_seam(self):
        folder = Path(__file__).resolve().parents[1] / "assets/models/anime_girl_3d_model"
        model = load_fbx_model(next(folder.glob("*.fbx")))
        mesh = model.body_primitives[0]
        np.testing.assert_allclose(mesh.weights.sum(axis=1), 1, atol=1e-5)
        # The shoulder, spine and moving pouch must all drive the new strap.
        strap = mesh.uv[:, 0] < -1.5
        self.assertGreater(np.count_nonzero(strap), 100)
        self.assertLess(mesh.pos[strap, 2].min(), -.30)
        self.assertGreater(mesh.pos[strap, 2].max(), .30)
        active = mesh.joints[strap][mesh.weights[strap] > 0]
        names = {model.bone_specs[int(i)][0] for i in active}
        self.assertEqual(names, {"chest", "spine", "hips", "toastBag"})
        # Weld UV splits before counting free edges around the repaired cut.
        pos, ids = np.unique(np.round(mesh.pos, 4), axis=0, return_inverse=True)
        faces = ids.ravel()[mesh.indices.reshape(-1, 3)]
        edges = np.vstack([faces[:, [i, i-1]] for i in range(3)])
        edges, counts = np.unique(np.sort(edges, axis=1), axis=0, return_counts=True)
        x, y, z = pos[edges[counts == 1]].mean(axis=1).T
        seam = (-0.84 < x) & (x < -0.38) & (3.1 < y) & (y < 3.8) & (abs(z) < 0.3)
        self.assertFalse(seam.any())

    def test_bag_inertia(self):
        def trajectory(x, y):
            anim = CompanionAnimator()
            anim.apply_drag_velocity(x, y)
            return np.array([anim.step(1/60).pose.get("toastBag").rot[2] for _ in range(180)])

        idle = trajectory(0, 0)
        for x, y, sign in ((1200, 0, -1), (-1200, 0, 1), (0, 1200, -1)):
            swing = (trajectory(x, y) - idle) * sign
            self.assertGreater(swing.max(), 0.8 if y else 2.7)
            self.assertLess(swing.min(), -0.1)
            self.assertLess(abs(swing[-1]), 0.05)
