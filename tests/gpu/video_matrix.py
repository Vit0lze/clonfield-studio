"""Run a fixed image-to-video comparison on one dedicated ComfyUI worker."""
import argparse
from dataclasses import asdict, dataclass
from functools import partial
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import threading
import time

import driver_take as scene
import cf_ltxv
import cf_wan
import cf_worker
import cf_workflows as workflows
import requests

SEED = scene.coastal.SEED
PRODUCT = ("Locked camera. A single drop falls into the water in front of the perfume bottle. "
           "Concentric ripples spread across the puddle, distorting the reflected light. "
           "The glass bottle and cap remain perfectly still and sharply in focus.")
PRODUCT_NEGATIVE = "moving bottle, rotating bottle, warped glass, camera shake, zoom, text, label, flicker"


@dataclass(frozen=True)
class Config:
    model: str
    steps: int = 20
    cfg: float = 5
    sampler: str = "uni_pc"
    fast: bool = False
    strength: float | None = None
    width: int = 832
    height: int = 480
    prompt: str = scene.ACTION
    negative: str = scene.NEGATIVE
    seconds_requested: int = 2


PORTRAIT = ("A single continuous observational close-up on a breezy coast at sunset. "
            "The woman looks to the right. Wind gently lifts a few loose strands of her hair. "
            "She blinks once, then her eyes meet the camera and she slowly smiles with her lips closed. "
            "The camera is steady. Her face stays in focus. Soft light stays constant.")

DIRECTED = ("A single uninterrupted close-up at sunset. A light sea breeze moves the loose strands "
            "at her temple. She spots a friend beside the lens. Her open eyes shift toward the lens first, "
            "then her head follows with a small, relaxed turn. Her gaze stays on her friend as the corners "
            "of her mouth lift into a gentle closed-mouth smile. She takes a quiet breath. "
            "The camera stays still, her eyes sharp in the same warm side light.")

CASES = {
    "portrait-directed-81": Config("a14b-q4", 4, 1, "euler", True, prompt=DIRECTED, negative="", seconds_requested=5),
    "portrait-81": Config("a14b-q4", 4, 1, "euler", True, prompt=PORTRAIT, negative="", seconds_requested=5),
    "driver-81": Config("a14b-q4", 4, 1, "euler", True, seconds_requested=5),
    "driver-hd": Config("a14b-q4", 4, 1, "euler", True, width=1248, height=720),
    "product-low": Config("a14b-q4", 4, 1, "euler", True, width=768, height=432,
                          prompt=PRODUCT, negative=PRODUCT_NEGATIVE),
    "product-hd": Config("a14b-q4", 4, 1, "euler", True, width=1280, height=720,
                         prompt=PRODUCT, negative=PRODUCT_NEGATIVE),
    "q6": Config("5b-q6"),
    "q8": Config("5b-q8"),
    "ltx": Config("ltxv-2b", 30, 3, "euler", strength=.15),
    "a14-full": Config("a14b-q4", 20, 3.5, "euler"),
    "fp16": Config("5b-fp16"),
    "q6-euler": Config("5b-q6", sampler="euler"),
    "q6-cfg": Config("5b-q6", cfg=3.5),
    "q6-steps": Config("5b-q6", steps=12),
    "a14-fast": Config("a14b-q4", 4, 1, "euler", True),
    "a14-q3-fast": Config("a14b-q3", 4, 1, "euler", True),
    "ltx-anchor": Config("ltxv-2b", 30, 3, "euler", strength=1.0),
    "ltx-anchor-20": Config("ltxv-2b", 20, 3, "euler", strength=1.0),
    "ltx-20": Config("ltxv-2b", 20, 3, "euler", strength=.15),
}


def make(config, image):
    if config.model == "ltxv-2b":
        res = requests.get(f"{workflows.SERVER}/object_info", timeout=60)
        res.raise_for_status()
        graph = cf_ltxv.build(res.json(), "image", config.prompt, config.seconds_requested, 16, config.width, config.height, config.steps,
                              config.cfg, SEED, negative=config.negative, strength=config.strength)
        if graph["73"]["inputs"]["sampler_name"] != config.sampler:
            raise ValueError("O sampler do LTX mudou no template.")
        return graph, partial(cf_ltxv.prepare, image=image)
    graph = cf_wan.make_graph(config.model, cf_wan.IMAGE_MODE, image, config.prompt, config.negative,
                              "Personalizado", config.seconds_requested, 16, config.steps, config.cfg, SEED,
                              width=config.width, height=config.height, fast=config.fast, vram_gb=14.6)
    graph["3"]["inputs"]["sampler_name"] = config.sampler
    return graph, partial(cf_wan.prepare, image=image, model_key=config.model, mode=cf_wan.IMAGE_MODE, fast=config.fast)


def sample_gpu(stop, samples):
    while not stop.is_set():
        try:
            raw = subprocess.check_output(["nvidia-smi", "--query-gpu=memory.used",
                                           "--format=csv,noheader,nounits"], timeout=6)
            samples.append(int(raw.splitlines()[0]))
        except (OSError, ValueError, IndexError, subprocess.SubprocessError):
            pass
        stop.wait(3)


def save(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def execute(case, image, root):
    config = CASES[case]
    dest = root / case
    dest.mkdir(parents=True, exist_ok=True)
    info = dict(**asdict(config), engine="ComfyUI", seed=SEED,
                image_sha256=hashlib.sha256(image.read_bytes()).hexdigest())
    if (dest / "run.json").exists():
        old = json.loads((dest / "run.json").read_text())
        old.setdefault("seconds_requested", 2)
        old.setdefault("width", 832)
        old.setdefault("height", 480)
        if not all(old.get(k) == v for k, v in info.items()):
            raise ValueError("A configuração ou imagem mudou. Use outra pasta.")
        if old.get("status") == "ok" and (dest / "wan.mp4").is_file():
            return
    shutil.copyfile(image, dest / "flux.png")
    samples, stop = [], threading.Event()
    monitor = threading.Thread(target=sample_gpu, args=(stop, samples), daemon=True)
    last = 0
    start = time.monotonic()
    monitor.start()

    def progress(f=None, desc="", **kwargs):
        nonlocal last
        if time.monotonic() - last >= 18:
            print(case, round(time.monotonic()-start), str(desc).split("http")[0][:100], flush=True)
            last = time.monotonic()

    def render(graph, files=None):
        job = workflows.run(graph, dest, progress, files=files, prepare=prepare, family=config.model, stall=2400)
        if job["status"] != "concluído":
            raise RuntimeError(job.get("message") or job["status"])
        name, = job["results"]
        return dest / job["id"] / name

    try:
        deadline = time.monotonic() + 180
        while not cf_worker.up(workflows.SERVER) and time.monotonic() < deadline:
            progress(desc="Aguardando inicialização do ComfyUI")
            time.sleep(3)
        if not cf_worker.ensure_up(workflows.SERVER):
            raise RuntimeError("Worker indisponível")
        graph, prepare = make(config, str(image.resolve()))
        save(dest / "graph.json", graph)
        if config.model.startswith("a14b-"):
            cf_worker.restart_if_bloated(workflows.SERVER, limit_gb=3)
            first, second = cf_wan.split_a14b(graph)
            latent = render(first)
            if not cf_worker.restart(workflows.SERVER):
                raise RuntimeError("O segundo especialista não iniciou.")
            second["71"]["inputs"]["latent"] = latent.name
            output = render(second, [latent])
        else:
            output = render(graph)
        if output.suffix.lower() != ".mp4":
            raise ValueError("Saída sem MP4.")
        shutil.copyfile(output, dest / "wan.mp4")
        info.update(status="ok", video_sha256=hashlib.sha256(output.read_bytes()).hexdigest())
    except Exception as error:
        info.update(status="failed", error=str(error).split("http")[0][-450:])
    finally:
        stop.set()
        monitor.join(timeout=8)
        info.update(seconds=round(time.monotonic()-start, 2), peak_mib=max(samples, default=None))
        save(dest / "run.json", info)
        print("FINISHED", case, info.get("status"), info["seconds"], info.get("error", ""), flush=True)
    return info


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("cases", choices=CASES, nargs="+")
    opts = parser.parse_args()
    failures = 0
    for key in opts.cases:
        result = execute(key, opts.image, opts.output)
        if result and result["status"] == "failed":
            failures += 1
            if failures >= 2:
                break
    raise SystemExit(bool(failures))
