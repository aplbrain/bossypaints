import unittest

import numpy as np
from scipy import ndimage as ndi

from bossypaints import propagation as p
from bossypaints.tasks import TaskInDB


class TrackedContourTest(unittest.TestCase):
    def setUp(self):
        x, y = 2**29 + 17, 43
        self.task = TaskInDB(
            id="test", priority=0, resolution=2,
            x_min=x, x_max=x + 120, y_min=y, y_max=y + 100, z_min=7, z_max=10,
        )
        self.box = p.CropBox(x, x + 120, y, y + 100)
        self.mask = np.zeros((100, 120), dtype=bool)
        self.mask[34:66, 42:72] = True
        self.mask[40:55, 50:62] = False
        self.seed = p._mask_to_polygons(self.mask, self.task, 3, 8, self.box, 0, 0.25)

    def propagate(self, target, z):
        def read(layer, box):
            image = self.mask if layer == 8 else target
            x, y = box.x0 - self.box.x0, box.y0 - self.box.y0
            return image[y:y + box.height, x:x + box.width].astype(float)

        ctx = p.PropagationContext(self.task, 3, 8, z, self.seed, read)
        result = p.propagate_segment("tracked_contour", ctx)
        for poly in result.polygons:
            self.assertEqual((poly.segmentID, poly.z), (3, z))
        return result.meta, p._rasterize_polygons_to_mask(result.polygons, self.task, self.box)

    def test_translation_preserves_hole_and_absolute_coordinates(self):
        target = ndi.shift(self.mask, (5, -11), order=0)
        meta, predicted = self.propagate(target, 7)
        self.assertEqual(meta["status"], "ok")
        np.testing.assert_array_equal(predicted, target)

    def test_blank_target_declines_instead_of_committing(self):
        meta, fallback = self.propagate(np.zeros_like(self.mask), 9)
        self.assertEqual(meta["status"], "uncertain")
        np.testing.assert_array_equal(fallback, self.mask)
