"""Render a five-second HunyuanVideo 1.5 shot using a local ComfyUI worker."""

import argparse
import hashlib
import json
import shutil
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
REPO = "Comfy-Org/HunyuanVideo_1.5_repackaged"
REVISION = "1405a2b738c29b890cf6d03fc038d8d3e92eeed7"
FILES = [
    (
        "split_files/clip_vision/sigclip_vision_patch14_384.safetensors",
        856505640,
        "1fee501deabac72f0ed17610307d7131e3e9d1e838d0363aa3c2b97a6e03fb33",
    ),
    (
        "split_files/diffusion_models/hunyuanvideo1.5_480p_i2v_step_distilled_fp8_scaled.safetensors",
        8335127098,
        "302636263ad01e2659a18b78e96e95f44433b92def7cae1dab29b5105eeb63b1",
    ),
    (
        "split_files/text_encoders/byt5_small_glyphxl_fp16.safetensors",
        438643184,
        "516910bb4c9b225370290e40585d1b0e6c8cd3583690f7eec2f7fb593990fb48",
    ),
    (
        "split_files/text_encoders/qwen_2.5_vl_7b_fp8_scaled.safetensors",
        9384670680,
        "cb5636d852a0ea6a9075ab1bef496c0db7aef13c02350571e388aea959c5c0b4",
    ),
    (
        "split_files/vae/hunyuanvideo15_vae_fp16.safetensors",
        2521292758,
        "e7c3091949c27e2d55ae6d5df917b99dadfebbf308e5a50d0ade0d16c90297ae",
    ),
]


def prepare_weights(directory):
    from concurrent.futures import ThreadPoolExecutor

    import cf_download

    def fetch(entry):
        name, size, sha = entry
        target = directory / name.removeprefix("split_files/")
        print("Fetching", target.name, flush=True)
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists():
            cf_download.fetch_hf(REPO, name, target, revision=REVISION)
        cf_download.verify_weight(target, size, sha)
        print("Verified", target.name, flush=True)

    with ThreadPoolExecutor(4) as pool:
        list(pool.map(fetch, FILES))


def build(image, prompt, seed=4351, steps=12):
    def weight(fragment):
        (value,) = [Path(f).name for f, _, _ in FILES if fragment in f]
        return value

    if steps not in (8, 12) or not prompt.strip():
        raise ValueError("Use 8 ou 12 passos e um prompt.")
    graph = {}

    def node(key, kind, **inputs):
        graph[key] = {"class_type": kind, "inputs": inputs}
        return [key, 0]

    photo = node("1", "LoadImage", image=Path(image).name)
    vision = node("2", "CLIPVisionLoader", clip_name=weight("sigclip"))
    features = node(
        "3", "CLIPVisionEncode", image=photo, clip_vision=vision, crop="center"
    )
    vae = node("4", "VAELoader", vae_name=weight("vae_fp16"))
    clip = node(
        "5",
        "DualCLIPLoader",
        clip_name1=weight("qwen"),
        clip_name2=weight("byt5"),
        type="hunyuan_video_15",
        device="default",
    )
    pos = node("6", "CLIPTextEncode", clip=clip, text=prompt)
    neg = node("7", "CLIPTextEncode", clip=clip, text="")
    node(
        "8",
        "HunyuanVideo15ImageToVideo",
        positive=pos,
        negative=neg,
        vae=vae,
        start_image=photo,
        clip_vision_output=features,
        width=832,
        height=480,
        length=121,
        batch_size=1,
    )
    unet = node(
        "9", "UNETLoader", unet_name=weight("step_distilled"), weight_dtype="default"
    )
    model = node("10", "ModelSamplingSD3", model=unet, shift=7.0)
    samples = node(
        "11",
        "KSampler",
        model=model,
        positive=["8", 0],
        negative=["8", 1],
        latent_image=["8", 2],
        seed=seed,
        steps=steps,
        cfg=1.0,
        sampler_name="euler",
        scheduler="simple",
        denoise=1.0,
    )
    decoded = node(
        "12",
        "VAEDecodeTiled",
        vae=vae,
        samples=samples,
        tile_size=512,
        overlap=64,
        temporal_size=64,
        temporal_overlap=8,
    )
    video = node("13", "CreateVideo", images=decoded, fps=24.0)
    node(
        "14",
        "SaveVideo",
        filename_prefix="ClonField/Hunyuan",
        format="mp4",
        video=video,
        **{"format.codec": "h264"},
    )
    return graph


def render(image, dest, prompt, steps):
    import cf_worker
    import cf_workflows as wf

    dest.mkdir(parents=True, exist_ok=True)
    if (dest / "hunyuan.mp4").exists():
        raise FileExistsError(dest / "hunyuan.mp4")
    for _ in range(120):
        if cf_worker.up(wf.SERVER):
            break
        time.sleep(1)
    if not cf_worker.up(wf.SERVER):
        raise RuntimeError("Worker indisponível")
    graph = build(image, prompt, steps=steps)
    (dest / "graph.json").write_text(json.dumps(graph, indent=2))
    start = time.monotonic()
    last = 0

    def progress(f=None, desc="", **kwargs):
        nonlocal last
        if time.monotonic() - last > 10:
            print(dest.name, round(time.monotonic() - start), desc[:110], flush=True)
            last = time.monotonic()

    job = wf.run(graph, dest, progress, files=[image], family="hunyuan", stall=1200)
    if job["status"] != "concluído":
        raise RuntimeError(str(job.get("message"))[:490])
    (filename,) = job["results"]
    video = dest / "hunyuan.mp4"
    shutil.copyfile(dest / job["id"] / filename, video)
    shutil.copyfile(image, dest / "flux.png")
    data = {
        "model": REPO,
        "revision": REVISION,
        "seed": 4351,
        "steps": steps,
        "prompt": prompt,
        "seconds": round(time.monotonic() - start, 2),
        "status": "ok",
        "image_sha256": hashlib.sha256(image.read_bytes()).hexdigest(),
        "video_sha256": hashlib.sha256(video.read_bytes()).hexdigest(),
    }
    (dest / "run.json").write_text(json.dumps(data, indent=2))
    print("FINISHED", dest.name, "ok", data["seconds"], flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", type=Path)
    parser.add_argument("dest", type=Path)
    parser.add_argument("--prompt", required=True)
    parser.add_argument("--steps", type=int, choices=(8, 12), default=12)
    parser.add_argument("--models", type=Path)
    args = parser.parse_args()
    if args.models:
        prepare_weights(args.models)
    render(args.image, args.dest, args.prompt, args.steps)
