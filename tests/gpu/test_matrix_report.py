import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import matrix_report as matrix


def point(x, edge=False):
    return dict(x=x, left_edge=edge, right_edge=False)


class MatrixReportTests(unittest.TestCase):
    def test_first_second_requires_all_seventeen_frames(self):
        rows = [point(i * 2) for i in range(20)]
        self.assertEqual(matrix.displacement(rows)["dx_q1_q17_px"], 32)
        rows[16]["left_edge"] = True
        self.assertIsNone(matrix.displacement(rows)["dx_q1_q17_px"])

    def test_cut_or_missing_stops_measurement(self):
        rows = [point(20), point(15), point(5, True), {}, point(99)]
        self.assertEqual(matrix.displacement(rows), dict(dx_px=-5, dx_q1_q17_px=None, tracked_frames=2,
                                                        edge_frames=1, missing_frames=1))
        self.assertIsNone(matrix.displacement(rows[2:])["dx_px"])
        self.assertIsNone(matrix.displacement([point(2), {}, point(10)])["dx_px"])

    @patch.object(matrix.driver_take, "track_paint")
    @patch.object(matrix.coastal_take, "review")
    def test_report(self, review, track):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "empty").mkdir()
            for name in ["b", "a #"]:
                folder = root / name
                folder.mkdir()
                for media in ["wan.mp4", "flux.png"]:
                    (folder / media).touch()
                audit = dict(sha256={"flux.png": name}, motion_review=dict(active=2, pairs=32),
                             quality=dict(freeze=[], black=[]), anchor_review=dict(frames=[dict(rgb_error=.1)]))
                (folder / "review.json").write_text(json.dumps(audit))
                (folder / "paint.json").write_text("[{}]")
            (root / "b/run.json").write_text(json.dumps(dict(
                model="<test>", seconds=0, prior_run=True, observation="<ok>", strength=0)))
            matrix.report(root)
            items = json.loads((root / "summary.json").read_text())
            self.assertEqual([i["name"] for i in items], ["a #", "b"])
            self.assertEqual(items[0]["run"], {})
            html = (root / "index.html").read_text()
            for expected in ("&lt;test&gt;", "0 s", "referências diferem", "a%20%23/wan.mp4", "Inconclusivo",
                             "força 0", "· execução anterior", "&lt;ok&gt;", "Mostrar todas"):
                self.assertIn(expected, html)
            review.assert_called_with(root / "b", wide=True)
            track.assert_called_with(root / "b")


if __name__ == "__main__":
    unittest.main()
