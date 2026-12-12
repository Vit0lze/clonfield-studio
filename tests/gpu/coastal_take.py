"""Reproduce a two-stage take with a running ComfyUI worker, or review it offline."""
import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import time
from functools import partial
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

SEED = 4351
IMAGE = ("Cinematic live action medium wide shot, a single bright red vintage convertible car in side profile "
         "on the left third of a wet empty coastal highway, facing right, ocean and dark cliffs behind it, "
         "late afternoon sunlight breaking through storm clouds, wet asphalt reflections, natural film texture, "
         "low angle 35mm, no text.")
ACTION = ("Locked-off side view. The red convertible accelerates briskly to the right along the wet road, "
          "wheels spinning fast. A trail of fine water spray follows the rear wheels. The camera stays still. "
          "Natural motion blur.")
NEGATIVE = "static, parked car, flicker, deformed wheels, morphing, text"
PLAN = dict(width=512, height=288, frames=33, fps=16, seconds=33/16)


def generate(stage, folder):
    import cf_workflows as workflows
    import cf_worker

    if not cf_worker.up(workflows.SERVER):
        raise SystemExit("Inicie o worker ComfyUI antes da geração.")
    if stage == "flux":
        import cf_model_lab as lab
        preset = lab.PRESETS["flux2"]
        names, sources = lab.names_and_sources(preset, {}, False)
        graph, uploads, _ = lab.make_graph(preset, names, IMAGE, "", 768, 448, 4, 1, SEED, [], 1, False)
        prepare = partial(lab.prepare, sources=sources, uploads=uploads)
        target = folder / "flux.png"
    else:
        import cf_wan as wan
        image = str((folder / "flux.png").resolve(strict=True))
        size = "Horizontal · 832 × 480" if stage == "wide" else "Horizontal · 512 × 288 (rápido)"
        graph = wan.make_graph("5b-q6", wan.IMAGE_MODE, image, ACTION, NEGATIVE,
                               size, 2, 16, 20, 5, SEED, vram_gb=14.6)
        if stage == "cfg":
            graph["3"]["inputs"]["cfg"] = 2.5
        if stage == "euler":
            graph["3"]["inputs"]["sampler_name"] = "euler"
        prepare = partial(wan.prepare, image=image, model_key="5b-q6", mode=wan.IMAGE_MODE)
        target = folder / "wan.mp4"
    if target.exists():
        raise SystemExit(f"Já existe {target}. Use outra pasta para uma nova execução.")
    start = time.monotonic()
    job = workflows.run(graph, folder, lambda *a, **kw: None, prepare=prepare, family=stage, stall=1200)
    if job["status"] != "concluído":
        raise SystemExit(job.get("message") or job["status"])
    result, = job["results"]
    source = folder / job["id"] / result
    if source.suffix.lower() != target.suffix:
        raise SystemExit(f"Formato inesperado em {source}")
    shutil.copyfile(source, target)
    print(target, round(time.monotonic() - start, 2), "s")


def review(folder, *, wide=False, size=None, frames=33):
    import cf_finish
    import cf_loop
    import cf_refine
    import cf_wan_review

    video, still = folder / "wan.mp4", folder / "flux.png"
    plan = dict(PLAN, width=832, height=480) if wide else PLAN
    if size is not None:
        plan = dict(PLAN, width=size[0], height=size[1])
    plan = dict(plan, frames=frames, seconds=frames / plan["fps"])
    audit = cf_finish.compare_video_delivery(video, plan)
    if audit["status"] != "ok":
        raise SystemExit(f"Entrega fora do plano {audit}")
    audit["sha256"] = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in (still, video)}
    audit["motion_review"] = cf_loop.motion_review(video, plan["frames"])
    audit["anchor_review"] = cf_wan_review.compare_anchors(
        video, audit["actual"], plan, [("start", still)], folder / "wan-start.png")
    quality = cf_refine.video_quality(video, lambda: None)
    audit["quality"] = {k: quality[k] for k in ("freeze", "black", "frame_count")}
    # Round up to full rows so a longer take is never truncated to its first 64 samples.
    rows = (frames * 30 + 8 * plan["fps"] - 1) // (8 * plan["fps"])
    vf = ("fps=30,scale=192:108:force_original_aspect_ratio=decrease,pad=192:108:(ow-iw)/2:(oh-ih)/2,drawtext=text='%{n}':x=4:y=4:fontsize=12:fontcolor=white:"
          f"box=1:boxcolor=black@0.7,tile=8x{rows}:padding=2:color=black")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(video), "-vf", vf, "-frames:v", "1",
                    "-q:v", "2", str(folder / "wan-30fps.jpg")], check=True)
    (folder / "review.json").write_text(json.dumps(audit, indent=2), encoding="utf-8")
    print(audit["motion_review"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("flux", "wan", "euler", "cfg", "wide", "review", "review-wide"))
    parser.add_argument("folder", type=Path)
    args = parser.parse_args()
    args.folder.mkdir(parents=True, exist_ok=True)
    if args.stage in ("review", "review-wide"):
        review(args.folder, wide=args.stage == "review-wide")
    else:
        generate(args.stage, args.folder)
