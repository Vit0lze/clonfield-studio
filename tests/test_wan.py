"""Wan 2.2 video on GGUF: pinned weights vs the real Hugging Face API, graphs vs the real ComfyUI v0.44.0 / ComfyUI-GGUF source (node and input
names), controls (seconds, FPS, size) and guard rails. NOTHING here generates a video: that needs a GPU (BLOQUEADO_GPU)."""
import ast
import os

import pytest
import requests

import cf_apps
import cf_tiers
import cf_wan as wan

COMFY_TAG = "v0.44.0"
RAW = "https://raw.githubusercontent.com/{repo}/{rev}/{path}"
SOURCES = {  # node class -> file in the ComfyUI repo at COMFY_TAG
    "nodes.py": ["CLIPLoader", "VAELoader", "UNETLoader", "CLIPTextEncode", "KSampler", "KSamplerAdvanced", "VAEDecode", "VAEDecodeTiled", "LoadImage"],
    "comfy_extras/nodes_model_advanced.py": ["ModelSamplingSD3"],
    "comfy_extras/nodes_wan.py": ["WanImageToVideo", "Wan22ImageToVideoLatent"],
    "comfy_extras/nodes_hunyuan.py": ["EmptyHunyuanLatentVideo"],
    "comfy_extras/nodes_video.py": ["CreateVideo", "SaveVideo"],
}


def online():
    try:
        return requests.head("https://huggingface.co", timeout=5).status_code < 500
    except requests.RequestException:
        return False


needs_net = pytest.mark.skipif(not online(), reason="sem rede")


def node_inputs(source, class_name):
    """Input names of a ComfyUI node from its source: INPUT_TYPES keys (v1) or every `.Input("name")` of define_schema (v3)."""
    tree = ast.parse(source)
    cls = next((n for n in ast.walk(tree) if isinstance(n, ast.ClassDef) and n.name == class_name), None)
    if cls is None:
        return None
    names = set()
    for fn in (n for n in cls.body if isinstance(n, ast.FunctionDef)):
        for node in ast.walk(fn):
            if isinstance(node, ast.Dict) and fn.name == "INPUT_TYPES":
                for key, value in zip(node.keys, node.values):
                    if isinstance(key, ast.Constant) and key.value in ("required", "optional") and isinstance(value, ast.Dict):
                        names |= {k.value for k in value.keys if isinstance(k, ast.Constant)}
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "Input" and node.args and isinstance(node.args[0], ast.Constant):
                names.add(node.args[0].value)
    return names


@pytest.fixture(scope="module")
def sources(tmp_path_factory):
    found = {}
    for path, classes in SOURCES.items():
        text = requests.get(RAW.format(repo="comfyanonymous/ComfyUI", rev=COMFY_TAG, path=path), timeout=30)
        text.raise_for_status()
        for name in classes:
            found[name] = node_inputs(text.text, name)
    gguf = requests.get(RAW.format(repo="city96/ComfyUI-GGUF", rev=wan.GGUF_PACK[1], path="nodes.py"), timeout=30)
    gguf.raise_for_status()
    found["UnetLoaderGGUF"] = node_inputs(gguf.text, "UnetLoaderGGUF")
    return found


@needs_net
@pytest.mark.parametrize("model", list(wan.MODELS))
@pytest.mark.parametrize("mode", [wan.TEXT_MODE, wan.IMAGE_MODE])
def test_graph_uses_only_real_node_and_input_names(sources, model, mode):
    image = "x.png" if mode == wan.IMAGE_MODE else None
    graph = wan.make_graph(model, mode, image, "uma raposa corre na neve", "", "Horizontal · 832 × 480", 3, 16, 20, 3.5, 7)
    for node_id, node in graph.items():
        known = sources.get(node["class_type"])
        assert known, f"{node['class_type']} não existe no ComfyUI {COMFY_TAG} / ComfyUI-GGUF fixado"
        given = {k for k in node["inputs"] if "." not in k}  # dotted keys are the nested widgets of a combo (format.codec)
        assert given <= known, f"{node['class_type']}: entradas inexistentes {sorted(given - known)}"
    # the links must point at nodes that exist
    for node in graph.values():
        for value in node["inputs"].values():
            if isinstance(value, list):
                assert value[0] in graph


@needs_net
def test_pinned_weights_match_the_real_hugging_face_listing():
    seen = set()
    for key in wan.MODELS:
        for mode in (wan.TEXT_MODE, wan.IMAGE_MODE):
            for folder, repo, filename, revision, size, sha in wan.files_for(key, mode, fast=True):
                if (repo, filename) in seen:
                    continue
                seen.add((repo, filename))
                info = requests.get(f"https://huggingface.co/api/models/{repo}/revision/{revision}", params={"blobs": "true"}, timeout=30).json()
                file = next(s for s in info["siblings"] if s["rfilename"] == filename)
                assert file["lfs"]["sha256"].startswith(sha), filename
                assert abs(file["size"] - size) <= max(8_000_000, size // 50), (filename, file["size"], size)


@needs_net
def test_gguf_pack_commit_exists_on_github():
    repo, commit = wan.GGUF_PACK
    response = requests.get(f"https://api.github.com/repos/{repo.removeprefix('https://github.com/')}/commits/{commit}", timeout=20)
    assert response.status_code == 200 and response.json()["sha"] == commit


@pytest.mark.parametrize("seconds,fps,expected", [(5, 16, 81), (3, 24, 73), (1, 8, 9), (10, 30, 301), (2.5, 16, 41)])
def test_seconds_and_fps_become_a_valid_4n_plus_1_length(seconds, fps, expected):
    frames = wan.frames_for(seconds, fps)
    assert frames == expected and (frames - 1) % 4 == 0


def test_a14b_is_two_samplers_over_two_weight_files_and_5b_is_one():
    a14b = wan.make_graph("a14b-q6", wan.TEXT_MODE, None, "p", "", "Horizontal · 832 × 480", 5, 16, 20, 3.5, 1)
    assert {n["inputs"]["unet_name"] for n in a14b.values() if n["class_type"] == "UnetLoaderGGUF"} == {"Wan2.2-T2V-A14B-HighNoise-Q6_K.gguf", "Wan2.2-T2V-A14B-LowNoise-Q6_K.gguf"}
    first, second = a14b["3"]["inputs"], a14b["4"]["inputs"]
    assert (first["start_at_step"], first["end_at_step"], first["return_with_leftover_noise"], first["add_noise"]) == (0, 10, "enable", "enable")
    assert (second["start_at_step"], second["add_noise"]) == (10, "disable") and a14b["8"]["inputs"]["samples"] == ["4", 0]
    five = wan.make_graph("5b-q6", wan.TEXT_MODE, None, "p", "", "Horizontal · 832 × 480", 5, 24, 20, 5, 1)
    assert [n["class_type"] for n in five.values()].count("KSampler") == 1 and five["37"]["class_type"] == "UnetLoaderGGUF"
    assert wan.make_graph("5b-fp16", wan.TEXT_MODE, None, "p", "", "Horizontal · 832 × 480", 5, 24, 20, 5, 1)["37"]["class_type"] == "UNETLoader"  # the original weights keep the core loader


def test_image_to_video_feeds_the_photo_and_uses_the_i2v_weights():
    g = wan.make_graph("a14b-q6", wan.IMAGE_MODE, "foto.png", "p", "", "Horizontal · 832 × 480", 5, 16, 20, 3.5, 1)
    assert g["55"]["class_type"] == "WanImageToVideo" and g["55"]["inputs"]["start_image"] == ["56", 0]
    assert g["37"]["inputs"]["unet_name"].startswith("Wan2.2-I2V-A14B-HighNoise")
    assert g["3"]["inputs"]["positive"] == ["55", 0] and g["3"]["inputs"]["latent_image"] == ["55", 2]
    with pytest.raises(ValueError, match="foto"):
        wan.make_graph("a14b-q6", wan.IMAGE_MODE, None, "p", "", "Horizontal · 832 × 480", 5, 16, 20, 3.5, 1)


def test_fps_and_length_reach_the_graph():
    g = wan.make_graph("5b-q6", wan.TEXT_MODE, None, "p", "", "Horizontal · 832 × 480", 3, 12, 20, 5, 1)
    assert g["57"]["inputs"]["fps"] == 12 and g["55"]["inputs"]["length"] == wan.frames_for(3, 12)


@pytest.mark.parametrize("kwargs,message", [
    (dict(size="Personalizado", width=830, height=480), "múltiplos"),                     # not a multiple of 16
    (dict(size="Personalizado", width=1920, height=1920), "limite"),                      # over the pixel budget
    (dict(seconds=0.2), "segundos"), (dict(seconds=60), "segundos"), (dict(fps=2), "quadros por segundo"),
    (dict(steps=3), "passos"), (dict(cfg=0), "CFG"), (dict(seed=-5), "seed"),
])
def test_bad_controls_are_refused_with_the_reason(kwargs, message):
    base = dict(model_key="5b-q6", mode=wan.TEXT_MODE, image=None, prompt="p", negative="", size="Horizontal · 832 × 480", seconds=3, fps=24, steps=20, cfg=5, seed=1, vram_gb=15)
    base.update(kwargs)
    with pytest.raises(ValueError, match=message):
        wan.make_graph(**base)


def test_5b_needs_multiples_of_32_and_a14b_of_16():
    ok = dict(mode=wan.TEXT_MODE, image=None, prompt="p", negative="", size="Personalizado", seconds=3, fps=16, steps=20, cfg=5, seed=1, vram_gb=24)
    wan.make_graph("a14b-q6", width=848, height=480, **ok)  # 848 = 53*16
    with pytest.raises(ValueError, match="32"):
        wan.make_graph("5b-q6", width=848, height=480, **ok)


def test_download_size_is_known_before_anything_downloads(tmp_path):
    total, missing = wan.download_gb("a14b-q6", wan.TEXT_MODE, tmp_path)
    assert 30 < total < 33 and missing == total  # two 12 GB files + text encoder + VAE
    assert wan.download_gb("5b-q6", wan.IMAGE_MODE, tmp_path)[0] < 14
    (tmp_path / "vae").mkdir()
    (tmp_path / "vae" / "wan2.2_vae.safetensors").write_bytes(b"x")
    assert wan.download_gb("5b-q6", wan.IMAGE_MODE, tmp_path)[1] < wan.download_gb("5b-q6", wan.IMAGE_MODE, tmp_path)[0]


def test_video_apps_expose_model_seconds_fps_size_and_variations():
    os.environ["CLONFIELD_FAKE_VRAM"] = "15"
    tier = cf_tiers.detect()
    for app_id, mode in (("text2video", wan.TEXT_MODE), ("animate", wan.IMAGE_MODE)):
        fields = {f["id"]: f for f in cf_apps.registry()[app_id].fields(tier)}
        assert fields["mode"]["default"] == mode
        assert {"model", "size", "seconds", "fps", "width", "height", "steps", "cfg", "seed", "variations"} <= set(fields)
        assert {o["value"] for o in fields["model"]["options"]} == set(wan.MODELS) | {"ltxv-2b"}
        assert "Personalizado" in {o["value"] for o in fields["size"]["options"]}
        assert fields["seconds"]["max"] == wan.SECONDS[1] and ("image" in fields) == (mode == wan.IMAGE_MODE)


def test_fast_mode_adds_the_two_lightx2v_loras_with_the_official_4_step_recipe():
    for mode, key in ((wan.TEXT_MODE, "t2v"), (wan.IMAGE_MODE, "i2v")):
        g = wan.make_graph("a14b-q6", mode, "foto.png" if mode == wan.IMAGE_MODE else None, "p", "", "Horizontal · 832 × 480", 5, 16, 20, 3.5, 1, fast=True)
        high, low = g["60"], g["61"]
        assert high["class_type"] == low["class_type"] == "LoraLoaderModelOnly" and high["inputs"]["model"] == ["37", 0] and low["inputs"]["model"] == ["47", 0]
        assert "high_noise" in high["inputs"]["lora_name"] and "low_noise" in low["inputs"]["lora_name"] and f"_{key}_" in high["inputs"]["lora_name"]
        assert g["48"]["inputs"] == dict(model=["60", 0], shift=5) and g["49"]["inputs"] == dict(model=["61", 0], shift=5)
        first, second = g["3"]["inputs"], g["4"]["inputs"]
        assert (first["steps"], first["cfg"], first["end_at_step"], second["start_at_step"]) == (4, 1.0, 2, 2)  # the form's steps/cfg are ignored
        assert second["model"] == ["49", 0] and first["model"] == ["48", 0]
    slow = wan.make_graph("a14b-q6", wan.TEXT_MODE, None, "p", "", "Horizontal · 832 × 480", 5, 16, 20, 3.5, 1)
    assert "60" not in slow and slow["48"]["inputs"]["shift"] == 8 and slow["3"]["inputs"]["steps"] == 20  # off by default: the old graph is unchanged


def test_fast_mode_is_refused_on_the_5b_and_adds_the_loras_to_the_download(tmp_path):
    with pytest.raises(ValueError, match="A14B"):
        wan.make_graph("5b-q6", wan.TEXT_MODE, None, "p", "", "Horizontal · 832 × 480", 3, 24, 20, 5, 1, fast=True)
    normal, fast = wan.download_gb("a14b-q6", wan.TEXT_MODE, tmp_path), wan.download_gb("a14b-q6", wan.TEXT_MODE, tmp_path, fast=True)
    assert abs((fast[0] - normal[0]) - 2.45) < 0.1  # two 1.23 GB LoRAs
    assert len(wan.files_for("a14b-q6", wan.IMAGE_MODE, fast=True)) == len(wan.files_for("a14b-q6", wan.IMAGE_MODE)) + 2
    assert wan.files_for("5b-q6", wan.TEXT_MODE, fast=True) == wan.files_for("5b-q6", wan.TEXT_MODE)


def test_first_last_frame_graph_feeds_both_pictures_to_the_wan_flf_node_and_keeps_the_two_samplers():
    g = wan.make_graph("a14b-q6", wan.FLF_MODE, "inicio.png", "um gato vira um leão", "", "Horizontal · 832 × 480", 5, 16, 20, 3.5, 1, end_image="fim.png")
    node = g["55"]
    assert node["class_type"] == "WanFirstLastFrameToVideo" and node["inputs"]["start_image"] == ["56", 0] and node["inputs"]["end_image"] == ["59", 0]
    assert g["56"]["class_type"] == g["59"]["class_type"] == "LoadImage" and g["56"]["inputs"]["image"] != g["59"]["inputs"]["image"]
    assert g["3"]["inputs"]["positive"] == ["55", 0] and g["3"]["inputs"]["negative"] == ["55", 1] and g["3"]["inputs"]["latent_image"] == ["55", 2]
    assert g["4"]["inputs"]["latent_image"] == ["3", 0] and node["inputs"]["length"] % 4 == 1
    assert [f[2] for f in wan.files_for("a14b-q6", wan.FLF_MODE)] == [f[2] for f in wan.files_for("a14b-q6", wan.IMAGE_MODE)]  # the I2V pair, as the official template uses
    fast = wan.make_graph("a14b-q6", wan.FLF_MODE, "i.png", "p", "", "Horizontal · 832 × 480", 5, 16, 20, 3.5, 1, fast=True, end_image="f.png")
    assert "_i2v_" in fast["60"]["inputs"]["lora_name"] and fast["3"]["inputs"]["steps"] == 4


def test_first_last_frame_needs_a14b_a_start_and_an_end():
    with pytest.raises(ValueError, match="A14B"):
        wan.make_graph("5b-q6", wan.FLF_MODE, "i.png", "p", "", "Horizontal · 832 × 480", 3, 24, 20, 5, 1, end_image="f.png")
    with pytest.raises(ValueError, match="quadro final"):
        wan.make_graph("a14b-q6", wan.FLF_MODE, "i.png", "p", "", "Horizontal · 832 × 480", 5, 16, 20, 3.5, 1)
    with pytest.raises(ValueError, match="foto"):
        wan.make_graph("a14b-q6", wan.FLF_MODE, None, "p", "", "Horizontal · 832 × 480", 5, 16, 20, 3.5, 1, end_image="f.png")


def test_flf_app_forces_the_a14b_models_and_a_loop_reuses_the_first_picture(monkeypatch, tmp_path):
    import cf_jobs
    import cf_tiers
    monkeypatch.setenv("CLONFIELD_FAKE_VRAM", "15")
    app = cf_apps.registry()["flf2v"]
    fields = {f["id"]: f for f in app.fields(cf_tiers.detect())}
    assert {o["value"] for o in fields["model"]["options"]} == {k for k, m in wan.MODELS.items() if m["kind"] == "a14b"} == {"a14b-q6", "a14b-q4", "a14b-q3"} and fields["model"]["default"] == "a14b-q4" and fields["loop"]["type"] == "switch" and fields["end_image"]["min"] == 0
    seen = {}

    def run(graph, out_dir, progress, **kwargs):
        seen["graph"], seen["prepare"] = graph, kwargs["prepare"]
        raise cf_jobs.JobError("parou antes do ComfyUI", "falhou")
    monkeypatch.setattr(cf_apps.workflows, "run", run)

    class Ctx:
        control = None
        out_dir = tmp_path
        class job: id = "j"
        def progress(self, *a, **k): pass
        def check(self): pass
    job = dict(mode=wan.FLF_MODE, model="a14b-q4", prompt="loop", size="Horizontal · 512 × 288 (rápido)", seconds=2, steps=20, seed=3, image=["/x/a.png"])
    with pytest.raises(cf_jobs.JobError, match="parou"):
        cf_apps.run_wan(Ctx(), dict(job, loop=True), cf_tiers.detect())
    assert seen["prepare"].keywords["end_image"] == "/x/a.png"  # the loop's last frame is the first picture
    with pytest.raises(cf_jobs.JobError, match="parou"):
        cf_apps.run_wan(Ctx(), dict(job, end_image=["/x/b.png"]), cf_tiers.detect())
    assert seen["prepare"].keywords["end_image"] == "/x/b.png"
    with pytest.raises(cf_jobs.JobError, match="quadro final"):
        cf_apps.run_wan(Ctx(), job, cf_tiers.detect())
    with pytest.raises(cf_jobs.JobError, match="A14B"):
        cf_apps.run_wan(Ctx(), dict(job, model="ltxv-2b", loop=True), cf_tiers.detect())


def test_the_q6_a14b_pair_is_refused_on_a_small_ram_machine_and_the_smaller_quants_are_not():
    """Measured on the 12.7 GB Colab T4: Q6_K (12 GB per expert) killed the worker and then the session; Q4_K_S ran to the end."""
    assert "12,7 GB".replace(",", ".") and wan.memory_problem("a14b-q6", ram_gb=12.7) and "Q4_K_S" in wan.memory_problem("a14b-q6", ram_gb=12.7)
    assert wan.memory_problem("a14b-q4", ram_gb=12.7) is None and wan.memory_problem("a14b-q3", ram_gb=12.7) is None
    assert wan.memory_problem("a14b-q6", ram_gb=64) is None and wan.memory_problem("5b-q6", ram_gb=12.7) is None
    assert "não conseguiu ler a RAM" in wan.memory_problem("a14b-q6", ram_gb=0)  # RAM unreadable: refuse the heavy pair (V9-P0)
    assert wan.memory_problem("a14b-q4", ram_gb=0) is None


def test_a14b_runs_two_prompts_with_the_memory_freed_between_them_and_the_latent_handed_over(monkeypatch, tmp_path):
    """The Q6_K pair, then even the Q4_K_S one, took the 12.7 GB Colab down when both experts shared one prompt."""
    import cf_apps
    import cf_tiers
    monkeypatch.setenv("CLONFIELD_FAKE_VRAM", "15")
    calls = []
    latent = tmp_path / "estagio1.latent"
    latent.write_bytes(b"x")
    clip = tmp_path / "clip.mp4"
    clip.write_bytes(b"x")

    def run(graph, out_dir, progress, **kwargs):
        calls.append(("run", sorted(graph, key=int), kwargs.get("files"), kwargs.get("title")))
        return {"status": "concluído", "id": "w", "results": []}
    monkeypatch.setattr(cf_apps.workflows, "run", run)
    monkeypatch.setattr(cf_apps.workflows, "free_models", lambda *a, **k: calls.append(("free",)))
    monkeypatch.setattr(cf_apps, "collect_job", lambda ctx, job: [latent] if sum(1 for c in calls if c[0] == "run") == 1 else [clip])
    import cf_worker
    monkeypatch.setattr(cf_worker, "restart_if_bloated", lambda *a, **k: False)
    monkeypatch.setattr(cf_worker, "restart", lambda *a, **k: False)  # restart impossible here (no real worker)...
    monkeypatch.setattr(cf_worker, "up", lambda *a, **k: True)        # ...but the worker answers: go on with /free and SAY so
    said = []

    class Ctx:
        control = None
        out_dir = tmp_path
        class job:
            id = "j"
            @staticmethod
            def update(**kw): pass
        def progress(self, *a, desc=None, **k): said.append(desc)
        def check(self): pass
    params = dict(mode=wan.FLF_MODE, model="a14b-q4", prompt="loop", size="Horizontal · 512 × 288 (rápido)", seconds=2, steps=20, seed=3,
                  image=["/x/a.png"], loop=True, fast=True)
    out = cf_apps.run_wan(Ctx(), dict(params), cf_tiers.detect())
    assert any(d and "seguindo só com /free" in d for d in said)  # the fallback is visible, not silent (V9-P0)
    assert [c[0] for c in calls] == ["run", "free", "run"]
    first, second = calls[0], calls[2]
    assert "70" in first[1] and "3" in first[1] and "4" not in first[1] and first[2] is None and "1/2" in first[3]
    assert "71" in second[1] and "4" in second[1] and "3" not in second[1] and second[2] == [latent] and "2/2" in second[3]
    assert out == [clip]  # the latent is an intermediate, never a result

    # the worker is gone after a failed restart: the second expert must not be sent against it
    calls.clear()
    monkeypatch.setattr(cf_worker, "up", lambda *a, **k: False)
    with pytest.raises(cf_apps.JobError, match="não voltou depois do reinício"):
        cf_apps.run_wan(Ctx(), dict(params), cf_tiers.detect())
    assert [c[0] for c in calls] == ["run"]


def test_cached_weights_report_verification_before_upload(tmp_path, monkeypatch):
    """Small real files exercise hashing without downloading production weights."""
    import hashlib
    files = []
    for name in ("high.gguf", "low.gguf"):
        content = name.encode()
        (tmp_path / name).write_bytes(content)
        files.append(("", "unused", name, "revision", len(content), hashlib.sha256(content).hexdigest()))
    monkeypatch.setenv("CLONFIELD_COMFY_MODELS", str(tmp_path))
    monkeypatch.setattr(wan, "files_for", lambda *args: files)
    monkeypatch.setattr(wan, "require_nodes", lambda *args: None)
    reports = []
    wan.prepare(None, {}, lambda f, desc: reports.append((f, desc)), image=None)
    assert 0 < reports[0][0] < reports[1][0] < .08
    assert "high.gguf (1/2)" in reports[0][1] and "low.gguf (2/2)" in reports[1][1]


@needs_net
def test_hd_decode_on_t4_uses_supported_tiles(sources):
    def build(vram):
        return wan.make_graph("a14b-q4", wan.IMAGE_MODE, "foto.png", "Uma gota cai na água.", "",
                              "Personalizado", 2, 16, 4, 1, 4351, 1280, 720, vram_gb=vram, fast=True)

    graph = build(14.6)
    first, second = wan.split_a14b(graph)
    assert "8" not in first
    assert second["8"]["class_type"] == "VAEDecodeTiled"
    assert set(second["8"]["inputs"]) <= sources["VAEDecodeTiled"]
    assert second["8"]["inputs"]["samples"] == ["4", 0]
    assert build(24)["8"]["class_type"] == "VAEDecode"
