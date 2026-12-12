import unittest
from fractions import Fraction
from unittest.mock import patch

import numpy as np

import cf_camera_review as camera
from cf_object_video import Clip


class CameraReviewTest(unittest.TestCase):
    def estimate(self, first, last, missing=False):
        masks = np.zeros((2, *first.shape), dtype=np.uint8)
        masks[0, 56:104, 80:128] = 255
        if not missing:
            masks[1, 60:108, 92:140] = 255
        images = np.stack((first, last))
        images[masks > 0] = 255
        clip = Clip(first.shape[1], first.shape[0], 81, Fraction(24))
        with patch.object(camera, "_ends", side_effect=[masks, images]):
            return camera.review("video", "mask", clip, lambda: None)

    def test_independent_motion(self):
        frame = np.random.default_rng(1).integers(0, 256, (160, 224), dtype=np.uint8)
        result = self.estimate(frame, np.roll(frame, (3, -7), axis=(0, 1)))
        self.assertEqual(result, dict(background_dx=-7, background_dy=3,
                                      subject_dx=12, subject_dy=4,
                                      relative_dx=19, relative_dy=1))

    def test_unusable_endpoints(self):
        flat = np.zeros((160, 224), dtype=np.uint8)
        periodic = np.tile(np.arange(8, dtype=np.uint8) * 30, (160, 28))
        self.assertIn("detail", self.estimate(flat, flat))
        self.assertIn("detail", self.estimate(periodic, periodic))
        self.assertIn("detail", self.estimate(flat, flat, missing=True))

    def test_conflicting_regions(self):
        frame = np.random.default_rng(2).integers(0, 256, (160, 224), dtype=np.uint8)
        other = np.roll(frame, 9, axis=1)
        other[:, :112] = np.roll(frame, -9, axis=1)[:, :112]
        self.assertIn("detail", self.estimate(frame, other))

    def test_cancellation_before_decode(self):
        def cancel():
            raise InterruptedError

        with self.assertRaises(InterruptedError):
            camera.review("video", "mask", Clip(160, 160, 2, Fraction(24)), cancel)
