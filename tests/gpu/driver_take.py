"""Screen three starting frames before spending GPU time on a driver take."""
import argparse
import json
import shutil
import subprocess
from pathlib import Path
from functools import partial

import coastal_take as coastal

IMAGE = "Live action film still. A single adult driver wearing a tan jacket and dark sunglasses is clearly visible in profile behind the wheel of a bright red open top vintage roadster. He looks forward to the right, both hands on the steering wheel. Side view from the driver's side at door height, entire car in the left half of frame facing right with empty wet road ahead on the right. Both wheels touching wet asphalt. Small streaks of spray behind rear tire. Coastal highway, ocean and distant cliffs, overcast sky with golden light through the clouds. Realistic reflections and muted natural colors, 35mm film."
ACTION = "Locked off camera at roadside, side profile. The driver keeps his hands on the wheel as the red roadster accelerates to the right. Both wheels spin clockwise, tires maintain contact with the asphalt, fine spray trails behind the tires. A reflection slides under the car. The cliffs, horizon and camera stay fixed."
NEGATIVE = "parked car, empty car, camera pan, zoom, distortion, subtitles, flicker, morphing, extra wheels, blurry driver"

SEEDS = (4351, 4352, 4353)


PRODUCT_IMAGE = 'Luxury perfume commercial, cinematic close product photography. A single rectangular heavy transparent glass perfume bottle filled halfway with amber liquid, thick glass base, satin black cylindrical cap, no lettering, no branding. Entire bottle centered on a wet black stone slab, reflection in a shallow puddle. Black background with one soft diagonal shaft of warm sunlight from the left and a cool rim light at right. A few isolated water droplets on the glass. Elegant minimal high contrast studio photography, sharp silhouette, 85 mm macro lens.'


PORTRAIT_IMAGE = 'Candid photograph on location, documentary portrait, adult Brazilian woman in her thirties with dark wavy shoulder-length hair and a weathered olive field jacket at a quiet coastal bus stop. Her eyes are open, looking just past camera to the right. A pensive neutral expression, natural skin texture, freckles, defined eyes, a few loose strands of hair. Shoulders and entire head visible, three-quarter angle. Warm evening side light with a soft cool sky. Out-of-focus ocean and grassy cliffs behind her. Subtle film grain, 50mm lens at f/2.8. No text.'


def frames(folder, *, product=False, portrait=False):
    import cf_model_lab as lab
    import cf_workflows as workflows

    preset = lab.PRESETS["flux2"]
    names, sources = lab.names_and_sources(preset, {}, False)
    prompt, width, height = (PRODUCT_IMAGE, 1536, 864) if product else (IMAGE, 832, 480)
    seeds = (5261,) if product else SEEDS
    if portrait:
        prompt, width, height, seeds = PORTRAIT_IMAGE, 1248, 704, (8154,)
    for seed in seeds:
        dest = folder / f"frame{seed}.png"
        if dest.exists():
            continue
        graph, uploads, _ = lab.make_graph(preset, names, prompt, "", width, height, 4, 1, seed, [], 1, False)
        prepare = partial(lab.prepare, sources=sources, uploads=uploads)
        job = workflows.run(graph, folder, lambda *a, **kw: None, prepare=prepare, family="flux", stall=1200)
        if job["status"] != "concluído":
            raise SystemExit(job.get("message") or job["status"])
        result, = job["results"]
        shutil.copyfile(folder / job["id"] / result, dest)


def animate(folder, seed, fast):
    import cf_apps
    import cf_jobs
    import cf_wan as wan

    model = "a14b-q4"
    dest = folder / ("fast" if fast else "full") / str(seed)
    dest.mkdir(parents=True, exist_ok=True)
    if (dest / "wan.mp4").exists():
        raise SystemExit("A tomada já existe. Escolha outra pasta.")
    image = str((folder / f"frame{seed}.png").resolve(strict=True))
    shutil.copyfile(image, dest / "flux.png")
    graph = wan.make_graph(model, wan.IMAGE_MODE, image, ACTION, NEGATIVE, "Horizontal · 832 × 480",
                           2, 16, 20, 3.5, coastal.SEED, fast=fast, vram_gb=14.6)
    (dest / "graph.json").write_text(json.dumps(graph, indent=2), encoding="utf-8")
    prepare = partial(wan.prepare, image=image, model_key=model, mode=wan.IMAGE_MODE, fast=fast)
    ctx = cf_jobs.Context(cf_jobs.Job("animate", "Motorista", {}, "gpu"), dest, None)
    result, = cf_apps.run_a14b_staged(ctx, graph, prepare, "Motorista", family="wan:" + model)
    shutil.copyfile(result, dest / "wan.mp4")


def track_paint(folder):
    """Track red paint in this particular shot. Reflections and occlusion can bias the centroid."""
    import numpy as np
    import cf_object_video

    video = folder / "wan.mp4"
    clip = cf_object_video.inspect(video)
    if (clip.width, clip.height, clip.frames) != (832, 480, 33):
        raise ValueError("Use o clipe nativo de 33 quadros em 832 × 480.")
    raw = subprocess.check_output(["ffmpeg", "-v", "error", "-nostdin", "-threads", "2", "-i", str(video),
                                   "-map", "0:v:0", "-pix_fmt", "rgb24", "-f", "rawvideo", "-"])
    rows = []
    for n, frame in enumerate(np.frombuffer(raw, np.uint8).reshape(33, 480, 832, 3), 1):
        r, g, b = frame[198:].transpose(2, 0, 1)
        y, x = np.nonzero((r > 90) & (r > 1.65*g) & (r > 1.5*b))
        row = dict(frame=n, pixels=len(x))
        if len(x) > 100:
            row.update(x=round(float(x.mean()), 2), y=round(float(y.mean()+198), 2),
                       left_edge=bool((x < 3).sum() >= 6), right_edge=bool((x >= 829).sum() >= 6))
        rows.append(row)
    (folder / "paint.json").write_text(json.dumps(rows, indent=2), encoding="utf-8")
    print("Centro horizontal da pintura a cada 8 quadros", [row.get("x") for row in rows[::8]])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("frames", "product", "portrait", "fast", "full", "review"))
    parser.add_argument("folder", type=Path)
    parser.add_argument("--seed", type=int, choices=SEEDS, help="Seed do quadro escolhido após inspeção")
    args = parser.parse_args()
    if args.stage == "review":
        coastal.review(args.folder, wide=True)
        track_paint(args.folder)
    elif args.stage in ("frames", "product", "portrait"):
        args.folder.mkdir(parents=True, exist_ok=True)
        frames(args.folder, product=args.stage == "product", portrait=args.stage == "portrait")
    elif args.seed is None:
        parser.error("Escolha o quadro com --seed.")
    else:
        animate(args.folder, args.seed, args.stage == "fast")
