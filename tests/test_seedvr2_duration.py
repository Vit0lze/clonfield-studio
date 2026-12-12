"""Video duration validation using real media and scripted ffprobe fallback."""
import json
import subprocess
from types import SimpleNamespace

import pytest

import cf_seedvr2


def test_short_video_with_longer_audio_is_accepted(tmp_path):
    source = tmp_path / "clip.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=green:s=64x64:r=10:d=1",
                    "-f", "lavfi", "-i", "sine=frequency=440:duration=3", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", str(source)], check=True)
    media = cf_seedvr2.validate(source, "Vídeo", cf_seedvr2.LIGHT, 1, 42, 256)
    assert abs(media["duration"] - 1) < 0.05 and media["frames"] == 10 and media["audio"]


def test_missing_video_duration_uses_frame_timestamps(tmp_path, monkeypatch):
    source = tmp_path / "clip"
    source.write_bytes(b"fake ffprobe input")
    probe = {"streams": [{"codec_type": "video", "width": 64, "height": 64, "nb_read_frames": "2", "avg_frame_rate": "2/1"}],
             "format": {"duration": "99"}}
    frames = {"frames": [{"best_effort_timestamp_time": "5.0", "pkt_duration_time": "0.5"},
                          {"best_effort_timestamp_time": "5.5", "pkt_duration_time": "0.5"}]}
    def run(args, **kwargs):
        return SimpleNamespace(stdout=json.dumps(frames if "-show_frames" in args else probe))
    monkeypatch.setattr(cf_seedvr2.shutil, "which", lambda _: "/usr/bin/ffprobe")
    monkeypatch.setattr(cf_seedvr2.subprocess, "run", run)
    assert cf_seedvr2.probe_media(source, "Vídeo")["duration"] == 1
    frames["frames"][-1].pop("pkt_duration_time")
    with pytest.raises(ValueError, match="duração da faixa de vídeo"):
        cf_seedvr2.probe_media(source, "Vídeo")
