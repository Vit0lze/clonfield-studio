"""Offline adapter tests using real FFmpeg and a deterministic tracker."""
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

import numpy as np

import cf_sam2


class TestSegmentation(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.source = Path(folder.name) / "source.mp4"
        self.output = Path(folder.name) / "mask.mp4"
        self.box = (0.25, 0.25, 0.5, 0.5)
        self.progress = Mock()
        subprocess.run([
            "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=red:s=64x32:r=24000/1001",
            "-frames:v", "4", "-c:v", "libx264", str(self.source),
        ], check=True)

    def run_segment(self, check=lambda: None):
        return cf_sam2.segment(self.source, self.output, self.box, "24000/1001", self.progress, check)

    @patch("cf_sam2._tracker")
    def test_moving_object(self, tracker):
        def predict(frame):
            self.assertEqual(frame.shape, (32, 64, 3))
            self.assertGreater(frame[0, 0, 0], 240)
            mask = np.zeros((32, 64), bool)
            left = (tracker.return_value.call_count - 1) * 8
            mask[8:24, left:left + 16] = True
            return mask

        tracker.return_value.side_effect = predict
        self.assertEqual(self.run_segment(), self.output)
        tracker.assert_called_once()
        self.assertEqual(tracker.call_args.args[:3], (self.box, 32, 64))
        info = json.loads(subprocess.check_output([
            "ffprobe", "-v", "error", "-show_streams", "-of", "json", str(self.output),
        ]))["streams"]
        self.assertEqual(len(info), 1)
        self.assertEqual([info[0][k] for k in ("width", "height", "nb_frames", "avg_frame_rate", "codec_name", "pix_fmt")],
                         [64, 32, "4", "24000/1001", "h264", "yuv420p"])
        raw = subprocess.check_output(["ffmpeg", "-v", "error", "-i", str(self.output),
                                       "-pix_fmt", "gray", "-f", "rawvideo", "pipe:1"])
        masks = np.frombuffer(raw, np.uint8).reshape(4, 32, 64)
        for index, mask in enumerate(masks):
            expected = np.zeros_like(mask)
            expected[8:24, index * 8:index * 8 + 16] = 255
            np.testing.assert_allclose(mask, expected, atol=4)
        self.assertEqual(self.progress.call_args.args, (1,))

    @patch("cf_sam2._tracker")
    def test_cancel_preserves_existing_output(self, tracker):
        self.output.write_bytes(b"previous")
        tracker.return_value.return_value = np.ones((32, 64), bool)

        def check():
            if tracker.return_value.call_count == 2:
                raise InterruptedError()

        with self.assertRaises(InterruptedError):
            self.run_segment(check)
        self.assertEqual(self.output.read_bytes(), b"previous")
        self.assertEqual(set(self.output.parent.iterdir()), {self.source, self.output})

    @patch("cf_sam2._tracker")
    def test_empty_first_mask(self, tracker):
        tracker.return_value.return_value = np.zeros((32, 64), bool)
        with self.assertRaisesRegex(ValueError, "objeto"):
            self.run_segment()
        self.assertFalse(self.output.exists())

    @patch("cf_sam2._tracker")
    def test_invalid_box(self, tracker):
        for self.box in [(0, 0, 0, 1), (0.7, 0, 0.5, 1), (0, float("nan"), 1, 1)]:
            with self.assertRaisesRegex(ValueError, "caixa"):
                self.run_segment()
        tracker.assert_not_called()

    def test_prompt_once_and_session_reuse(self):
        from types import SimpleNamespace

        transformers = Mock()
        torch = SimpleNamespace(cuda=Mock(), inference_mode=lambda: lambda func: func)
        torch.cuda.is_available.return_value = False
        processor = transformers.Sam2VideoProcessor.from_pretrained.return_value
        model = transformers.Sam2VideoModel.from_pretrained.return_value.to.return_value.eval.return_value
        session = processor.init_video_session.return_value
        processor.return_value.pixel_values = ["pixels"]
        tensor = Mock()
        tensor.cpu.return_value.numpy.return_value = np.ones((32, 64), bool)
        tiles = np.empty((1, 1), dtype=object)
        tiles[0, 0] = tensor
        processor.post_process_masks.return_value = [tiles]
        with patch.dict("sys.modules", {"torch": torch, "transformers": transformers}):
            self.run_segment()
        processor.add_inputs_to_inference_session.assert_called_once_with(
            inference_session=session, frame_idx=0, obj_ids=1,
            input_boxes=[[[16, 8, 48, 24]]], original_size=(32, 64),
        )
        self.assertEqual(model.call_count, 4)
        for item in model.call_args_list:
            self.assertEqual(item.kwargs, {"inference_session": session, "frame": "pixels"})
