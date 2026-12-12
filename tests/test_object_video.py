"""Short object edits with real CFR video, audio, temporal padding and color protection."""
from fractions import Fraction
import subprocess

import pytest

import cf_object_video as obj


def clip(path, color, *, mask=False, audio=False, size="162x144", count=10):
    cmd = ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"color={color}:s={size}:r=10:d={count/10}"]
    if audio:
        cmd += ["-f", "lavfi", "-i", "sine=duration=1:frequency=731", "-c:a", "aac"]
    if mask:
        cmd += ["-vf", "drawbox=0:0:80:144:white:t=fill"]
    subprocess.run(cmd + ["-c:v", "libx264", "-threads", "1", str(path)], check=True)
    return path


def test_edit_restores_original_timing_audio_and_protected_color(tmp_path):
    source = clip(tmp_path / "red.mp4", "red", audio=True)
    matte = clip(tmp_path / "matte.mp4", "black", mask=True)
    info = obj.inspect(source)
    assert info == obj.Clip(162, 144, 10, Fraction(10))
    prepared = obj.aligned_inputs(source, matte, tmp_path, info)
    assert [obj.inspect(p) for p in prepared] == [obj.Clip(160, 144, 13, Fraction(10))] * 2
    raw = clip(tmp_path / "generated.mp4", "blue", size="160x144", count=13)
    output = obj.composite(source, matte, raw, tmp_path / "final.mp4", info)
    assert obj.inspect(output) == info
    audio = subprocess.check_output(["ffmpeg", "-v", "error", "-i", output, "-map", "0:a:0", "-f", "s16le", "-"])
    assert len(audio) >= 44100 * 2 * .98 and max(audio) > 0
    pixels = subprocess.check_output(["ffmpeg", "-v", "error", "-i", output, "-map", "0:v", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"])
    for n in range(10):
        start = (n * 144 + 70) * 162 * 3
        for x, primary in [(40, 2), (130, 0)]:
            offset = start + x * 3
            rgb = pixels[offset:offset+3]
            assert rgb[primary] > 230 and rgb[2-primary] < 20


def test_alignment_rejects_wrong_mask_and_bad_delivery(tmp_path):
    video = clip(tmp_path / "source.mp4", "red")
    info = obj.inspect(video)
    wrong = clip(tmp_path / "short.mp4", "white", count=9)
    with pytest.raises(ValueError, match="máscara"):
        obj.aligned_inputs(video, wrong, tmp_path, info)
    with pytest.raises(ValueError, match="VACE"):
        obj.composite(video, video, wrong, tmp_path / "out.mp4", info)
    with pytest.raises(ValueError, match="81 quadros"):
        obj.inspect(clip(tmp_path / "long.mp4", "blue", count=82))


@pytest.mark.parametrize("boxes", [[], [[]], [{}], [dict(x=0, y=0, w=0, h=1)],
                                    [dict(x=.4, y=.5, w=.7, h=.4)], [dict(x=False, y=0, w=1, h=1)]])
def test_single_selection_only(boxes):
    with pytest.raises(ValueError):
        obj.selection(boxes)


def test_color_uses_real_mask_without_gpu_and_rejects_empty_masks(tmp_path):
    source = clip(tmp_path / "original.mp4", "red")
    mask = clip(tmp_path / "mask.mp4", "black", mask=True)
    blank = clip(tmp_path / "empty.mp4", "black")
    with pytest.raises(ValueError, match="branca"):
        obj.aligned_inputs(source, blank, tmp_path, obj.inspect(source))
    with pytest.raises(ValueError, match="matiz"):
        obj.recolor(source, mask, tmp_path / "out.mp4", float("nan"), 1)
    out = obj.recolor(source, mask, tmp_path / "blue.mp4", -120, 1)
    rgb = subprocess.check_output(["ffmpeg", "-v", "error", "-i", out, "-vf", "format=rgb24,scale=2:1:flags=area",
                                   "-frames:v", "1", "-pix_fmt", "rgb24", "-f", "rawvideo", "-"])
    assert rgb[2] > rgb[0] + 100 and rgb[3] > rgb[5] + 100


@pytest.mark.anyio
@pytest.mark.parametrize("anyio_backend", ["asyncio"])
@pytest.mark.parametrize("origin", ["text", "cast", "upload"])
async def test_vace_api_with_simulated_generation_and_real_composite(tmp_path, monkeypatch, asgi_loop_tick, origin):
    import asyncio
    from pathlib import Path
    from httpx import ASGITransport, AsyncClient
    import cf_api
    import cf_apps
    import cf_factory

    monkeypatch.setenv("CLONFIELD_FAKE_VRAM", "15")
    monkeypatch.setattr(cf_factory, "configure", lambda _: None)
    captured = []

    def simulate_worker(graph, out_dir, progress, *, prepare, **_):
        if origin != "text":
            from PIL import Image
            assert "Carro (azul)" in graph["14"]["inputs"]["text"]
            assert graph["16"]["inputs"]["reference_image"] == ["21", 0]
            with Image.open(prepare.keywords["reference"]) as image:
                assert image.size == (160, 144)
        captured.append(graph["17"]["inputs"]["seed"])
        assert obj.inspect(prepare.keywords["video"]) == obj.inspect(prepare.keywords["mask"])
        folder = Path(out_dir) / "generated"
        folder.mkdir()
        raw = clip(folder / "model.mp4", "blue", count=13, size="160x144")
        return dict(id=folder.name, status="concluído", results=[raw.name])

    monkeypatch.setattr(cf_apps.workflows, "run", simulate_worker)
    app = cf_api.build_app(tmp_path, tmp_path / "out", lambda token: token == "t", "test")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test/clonfield/api/",
                           headers={"Authorization": "Bearer t"}) as client:
        params = dict(prompt="Blue car", seed=-1)
        if origin != "text":
            import cf_cast
            photo = Path(__file__).parent / "e2e/fixtures/portrait.png"
            cf_cast.add(tmp_path, "Carro", "azul", str(photo))
            params["prompt"] = "@Carro"
            if origin == "upload":
                ref, = (await client.post("upload", files={"files": (photo.name, photo.read_bytes(), "image/png")})).raise_for_status().json()
                params["reference"] = [ref["id"]]
        for key in ("video", "mask"):
            file = clip(tmp_path / f"{key}.mp4", "black" if key == "mask" else "red", mask=key == "mask")
            upload, = (await client.post("upload", files={"files": (file.name, file.read_bytes(), "video/mp4")})).raise_for_status().json()
            params[key] = [upload["id"]]
        for change in ({"prompt": "@Inexistente"}, {"cfg": 20}, {"steps": 2.4}, {"prompt": " "}, {"video": params["video"]*2}):
            assert (await client.post("jobs", json=dict(app="vace", params={**params, **change}))).status_code == 400
        assert not captured
        done = (await client.post("jobs", json=dict(app="vace", params=params))).raise_for_status().json()
        async with asyncio.timeout(20):
            while done["status"] in ("fila", "executando"):
                await asyncio.sleep(.05)
                done = (await client.get("jobs/" + done["id"])).raise_for_status().json()
        assert done["status"] == "concluído", done
        result, = done["results"]
        assert result["name"].startswith("vace-")
        settings = (await client.get(f"jobs/{done['id']}/object-settings")).raise_for_status().json()["values"]
        assert settings["seed"] == captured[0] and settings["video"][0]["id"] == params["video"][0]
        assert [item["id"] for item in settings["reference"]] == params.get("reference", [])
        review = done["object_review"]
        assert review["seed"] == captured[0] and review["origin"] == origin
        assert [row["frame"] for row in review["rows"]] == [1, 6, 10]
        assert "preview_url" in review and "preview_path" not in review
        made = (await client.post("assets", json={"from": {"result": result["path"]},
                                                 "job_id": done["id"]})).raise_for_status().json()
        assert made["version"]["recipe"]["params"]["seed"] == captured[0] >= 0
        assert "preview_path" not in made["version"]["recipe"]["object_review"]
