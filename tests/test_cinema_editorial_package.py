"""Real Cinema API, FFmpeg and portable editorial package."""

import asyncio
import hashlib
import io
import json
import struct
import subprocess
import wave
import zipfile

from httpx import ASGITransport, AsyncClient
import pytest

import cf_api
import cf_asset_graph
import cf_cinema
import cf_factory
import cf_jobs


def reference(clip):
    return clip["media_references"][clip["active_media_reference_key"]]["target_url"]


@pytest.mark.anyio
@pytest.mark.parametrize("anyio_backend", ["asyncio"])
async def test_editorial_package_publishes_exact_shots_and_three_stems(tmp_path, monkeypatch, asgi_loop_tick):
    monkeypatch.setattr(cf_factory, "configure", lambda _base: None)
    base = tmp_path / "estúdio d'arte"
    out = base / "outputs"
    app = cf_api.build_app(base, out, lambda value: value == "test", "test")
    tone = tmp_path / "tone.wav"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=f=220:d=1.25:r=48000", str(tone)], check=True)
    sound = cf_asset_graph.publish(base, tone, [tmp_path], kind="audio")["version"]["version_id"]
    timeline = {
        "schema": "Timeline.v1", "fps": 24, "size": [160, 160],
        "video": [{"id": "red", "src": {"color": "red"}, "dur": 0.5},
                  {"id": "blue", "src": {"color": "blue"}, "dur": 0.75}],
        "audio": {"music": [{"src": sound, "at": 0, "dur": 1.25}]}, "mix": {"music": -8},
    }
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver",
                           headers={"Authorization": "Bearer test"}) as client:
        created = await client.post("/clonfield/api/cinema/projects", json={"title": "Corte editorial", "timeline": timeline})
        project = created.raise_for_status().json()
        route = f"/clonfield/api/cinema/projects/{project['id']}"
        invalid = await client.post(route + "/export", json={"editorial": "sim"})
        assert invalid.status_code == 400
        invalid_cuts = await client.post(route + "/export", json={"cuts": [{}]})
        assert invalid_cuts.status_code == 400
        request = await client.post(route + "/export", json={"editorial": True})
        job = request.raise_for_status().json()
        for _ in range(400):
            job = (await client.get("/clonfield/api/jobs/" + job["id"])).raise_for_status().json()
            if job["status"] not in ("fila", "executando"):
                break
            await asyncio.sleep(.04)
        assert job["status"] == "concluído", job
        package, = [result for result in job["results"] if result["name"].endswith("-principal-editorial.zip")]
        wire = (await client.get(package["url"])).raise_for_status().content
        history = (await client.get(route)).raise_for_status().json()
        assert history["last_good"] == job["id"]
        assert history["exports"][-1]["editorial"] is True

        publish = cf_jobs.Manager._publish

        def missing_zip(manager, running, files):
            return [item for item in publish(manager, running, files) if not item["name"].endswith("-editorial.zip")]

        monkeypatch.setattr(cf_jobs.Manager, "_publish", missing_zip)
        rejected = (await client.post(route + "/export", json={"editorial": True})).raise_for_status().json()
        for _ in range(400):
            rejected = (await client.get("/clonfield/api/jobs/" + rejected["id"])).raise_for_status().json()
            if rejected["status"] not in ("fila", "executando"):
                break
            await asyncio.sleep(.04)
        assert rejected["status"] == "falhou" and not rejected["results"]
        history = (await client.get(route)).raise_for_status().json()
        assert history["last_good"] == job["id"]
        assert history["exports"][-1]["status"] == "falhou"

    with zipfile.ZipFile(io.BytesIO(wire)) as bundle:
        assert bundle.testzip() is None
        otio = json.loads(bundle.read("timeline.otio"))
        original = json.loads(bundle.read("timeline-clonfield.json"))
        assert [shot["id"] for shot in original["video"]] == ["red", "blue"]
        assert original["audio"]["music"][0]["src"] == sound
        assert original["mix"]["music"] == -8
        tracks = otio["tracks"]["children"]
        assert [track["kind"] for track in tracks] == ["Video", "Audio"]
        assert otio["metadata"]["clonfield"]["format"] == "conformed"
        master_clip, = tracks[1]["children"]
        assert reference(master_clip) == "audio/mix.wav"
        master = bundle.read(reference(master_clip))
        assert master_clip["metadata"]["clonfield"]["sha256"] == hashlib.sha256(master).hexdigest()
        master_path = tmp_path / "master.wav"
        master_path.write_bytes(master)
        film, = [result for result in job["results"] if result["name"].endswith(".mp4")]
        remix = json.loads(bundle.read(otio["metadata"]["clonfield"]["remix"]))
        remix_tracks = remix["tracks"]["children"]
        assert [track["kind"] for track in remix_tracks] == ["Video", "Audio", "Audio", "Audio"]
        assert remix_tracks[0] == tracks[0]
        for clip, expected in zip(tracks[0]["children"], (12, 18), strict=True):
            media = bundle.read(reference(clip))
            path = tmp_path / f"shot-{expected}.mp4"
            path.write_bytes(media)
            assert subprocess.check_output([
                "ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                "stream=nb_frames", "-of", "csv=p=0", str(path),
            ]).strip() == str(expected).encode()
            assert clip["source_range"]["start_time"]["value"] == 0
            assert clip["source_range"]["duration"]["value"] == expected
            assert clip["metadata"]["clonfield"]["sha256"] == hashlib.sha256(media).hexdigest()
        for track in remix_tracks[1:]:
            clip, = track["children"]
            assert clip["source_range"]["duration"]["value"] == 30
            assert bundle.read(reference(clip))[:4] == b"RIFF"
        music_clip, = remix_tracks[2]["children"]
        # The Cinema writes float WAVs. Verify audible samples after decoding to PCM.
        music_wav = tmp_path / "music.wav"
        music_wav.write_bytes(bundle.read(reference(music_clip)))
        decoded = tmp_path / "music-pcm.wav"
        subprocess.run(["ffmpeg", "-v", "error", "-i", str(music_wav), "-c:a", "pcm_s16le", str(decoded)], check=True)
        with wave.open(str(decoded), "rb") as samples:
            assert samples.getnframes() == 60_000
            assert any(samples.readframes(60_000))
        def rms(path, stream):
            data = subprocess.check_output(["ffmpeg", "-v", "error", "-i", str(path), "-map", stream,
                                            "-ac", "1", "-t", "1.25", "-f", "s16le", "-"])
            return (sum(value * value for (value,) in struct.iter_unpack("<h", data)) / (len(data) // 2)) ** .5

        master_rms = rms(master_path, "0:a:0")
        assert master_rms == pytest.approx(rms(out / film["path"], "0:a:0"), rel=.04)
        assert master_rms != pytest.approx(rms(music_wav, "0:a:0"), rel=.10)

    record_file, = [result for result in job["results"] if result["name"].endswith(".render.json")]
    record = json.loads((out / record_file["path"]).read_text())
    record["segments"][0]["sha256"] = "0" * 64
    package_path = out / package["path"]
    with pytest.raises(ValueError, match="mudou"):
        cf_cinema.editorial_package(base, record, package_path.parent)
    assert package_path.read_bytes() == wire
    assert not list(package_path.parent.glob(".*.part"))
