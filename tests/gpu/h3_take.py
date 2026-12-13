"""Render a MiniMax H3 image-to-video test on a provisioned worker with licensed local weights."""

import argparse
import hashlib
import json
import shutil
import sys
import time
from pathlib import Path

from h3_workflow import build

PROMPT = (
    "A single continuous documentary shot in real time, natural everyday pace. "
    "One adult woman in an olive jacket waits by the coast at sunset. Her hair moves lightly "
    "in the breeze. She glances straight into the lens, gives a quick understated closed-mouth "
    "smile, then looks back to the ocean. The camera stays on a tripod. Quiet natural sound of surf "
    "and a faint breeze. No dialogue or music."
)


CAR_PROMPT = (
    "Single continuous live action shot at normal speed, filmed from a stationary tripod on the "
    "shoulder of a wet coastal highway. For a brief beat the red convertible idles at rest. The engine "
    "revs. The driver accelerates briskly to the right, the rear suspension compresses and the front "
    "rises slightly as the tires grip. Both wheels spin faster and faster, the spokes blur. A low trail "
    "of fine mist flies backward along the asphalt. The car exits completely past the right edge about "
    "three seconds into the shot. The tripod holds on the empty road for two seconds as the spray "
    "settles. The background cliffs, horizon and guardrail stay in precisely the same position "
    "throughout. Natural synchronized sound of the engine rising in pitch and fading into the distance, "
    "wet tires and ocean wind."
)


def take_graph(image, prompt=PROMPT):
    graph = build(prompt, first_frame=Path(image).name)
    graph["16"]["inputs"].update(
        {"format": "mp4", "codec": "h264", "format.codec": "h264"}
    )
    return graph


def render(image, output, prompt=PROMPT):
    import cf_workflows as worker

    image = image.resolve(strict=True)
    graph = take_graph(image, prompt)
    output.mkdir(parents=True, exist_ok=False)
    (output / "graph.json").write_text(json.dumps(graph, indent=2), encoding="utf8")
    start = time.monotonic()

    def progress(f=None, desc="", **kwargs):
        print(round(time.monotonic() - start), desc, flush=True)

    job = worker.run(graph, output, progress, files=[image], family="h3", stall=1300)
    if job["status"] != "concluído":
        raise RuntimeError(job.get("message") or job["status"])
    (filename,) = job["results"]
    target = output / "h3.mp4"
    shutil.copyfile(output / job["id"] / filename, target)
    shutil.copyfile(image, output / "flux.png")
    report = {
        "model": "MiniMax-H3",
        "prompt": prompt,
        "status": "ok",
        "seconds": round(time.monotonic() - start, 2),
        "image_sha256": hashlib.sha256(image.read_bytes()).hexdigest(),
        "video_sha256": hashlib.sha256(target.read_bytes()).hexdigest(),
    }
    (output / "run.json").write_text(json.dumps(report, indent=2), encoding="utf8")


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", type=Path)
    parser.add_argument("output", type=Path)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--prompt")
    group.add_argument("--car", action="store_true")
    args = parser.parse_args()
    render(args.image, args.output, CAR_PROMPT if args.car else (args.prompt or PROMPT))
