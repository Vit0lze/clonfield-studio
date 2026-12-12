import subprocess
from types import SimpleNamespace

import pytest

import cf_apps
from cf_jobs import JobError
import cf_openjutsu


@pytest.mark.parametrize("values", [{"quality": 480.9}, {"seed": 1.9}, {"seed": True}])
def test_job_rejects_invalid_values_before_launch(monkeypatch, values):
    monkeypatch.setattr(cf_apps.workflows, "run", lambda *a, **k: pytest.fail("Job enviado com parâmetros inválidos."))
    with pytest.raises(JobError, match="seed inteira"):
        cf_apps.run_openjutsu(SimpleNamespace(), values, {})


def test_half_frame_shortfall_rejected_before_upload(monkeypatch):
    graph = cf_openjutsu.build_graph(.004, 5.013, 480, "", 7)
    assert graph["trim"]["inputs"]["start_time"] == .004
    assert graph["trim"]["inputs"]["duration"] == graph["31"]["inputs"]["duration_seconds"] == 5.013
    monkeypatch.setattr(cf_openjutsu, "check_worker", lambda _: None)
    monkeypatch.setattr(cf_openjutsu, "video_duration", lambda _: 5.0)
    monkeypatch.setattr(cf_openjutsu, "require_nodes", lambda *a: pytest.fail("Consulta ao grafo antes da validação do trecho."))
    with pytest.raises(ValueError, match="ultrapassa a duração da imagem"):
        cf_openjutsu.prepare(None, graph, None, video="plate.mp4", character="ref.png", anchor=None)


def test_longer_audio_does_not_extend_the_available_picture(tmp_path, monkeypatch):
    source = tmp_path / "plate.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=red:s=160x160:r=24:d=4.95",
                    "-f", "lavfi", "-i", "sine=frequency=440:duration=5.2", "-c:v", "libx264",
                    "-threads", "2", "-c:a", "aac", str(source)], check=True)
    assert cf_openjutsu.video_duration(str(source)) == pytest.approx(119 / 24)
    graph = cf_openjutsu.build_graph(0, 5, 480, "", 7)
    monkeypatch.setattr(cf_openjutsu, "check_worker", lambda _: None)
    monkeypatch.setattr(cf_openjutsu, "require_nodes", lambda *a: pytest.fail("Trecho curto chegou ao preparo do grafo."))
    with pytest.raises(ValueError, match="ultrapassa a duração da imagem"):
        cf_openjutsu.prepare(None, graph, None, video=source, character="ref.png", anchor=None)


def test_review_offsets_from_first_source_picture_not_earlier_audio(tmp_path):
    source = tmp_path / "atuação.mkv"
    subprocess.run(["ffmpeg", "-v", "error", "-itsoffset", "0.5", "-f", "lavfi", "-i",
                    "color=blue:s=160x160:r=10:d=2", "-f", "lavfi", "-i", "sine=d=4:r=48000",
                    "-map", "0:v", "-map", "1:a", "-c:v", "libx264", "-threads", "1", "-c:a", "pcm_s16le", str(source)], check=True)
    window = cf_openjutsu.review_window(source, .7, 2)
    assert window["has_audio"]
    assert window["offset"] == pytest.approx(1.2)
    assert window["duration"] == pytest.approx(1.3)
