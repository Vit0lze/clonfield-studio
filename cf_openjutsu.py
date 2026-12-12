"""OpenJutsu API graph adapted to the local ComfyUI job runner."""

import json
import math
import secrets
import subprocess
from pathlib import Path

from cf_finish import media_command, video_duration
from cf_seedvr2 import upload_input
from cf_workflows import require_nodes

ROOT = Path(__file__).resolve().parent
TEMPLATE = ROOT / "vendor/openjutsu/workflows/swap.api.json"
UPSTREAM_REVISION = "70ec62df0eda7c58697ea3ac2050588513651583"
MIN_GPU_BYTES = 90 * 1024**3
INPUTS = {"source": ("video", ("video",)), "character": ("character", ("image", "character")), "anchor": ("anchor", ("image", "character"))}


def review_window(path, start, seconds):
    """Locate the requested comparison window on the source player's clock."""
    import cf_cinema

    try:
        first, length = cf_cinema._stream_clock(path, "v:0")
        probe = json.loads(media_command(["ffprobe", "-v", "error", "-show_entries", "format=start_time:stream=codec_type",
                                         "-of", "json", str(path)], 20))
        reported = probe.get("format", {}).get("start_time")
        origin = first if reported in (None, "N/A") else float(reported)
    except (OSError, TypeError, ValueError, subprocess.SubprocessError) as exc:
        raise ValueError("Não consegui ler o relógio de imagem da tomada original.") from exc
    if not math.isfinite(origin) or length - start <= 0:
        raise ValueError("O trecho não está disponível no relógio de imagem da tomada original.")
    return dict(offset=max(0., first - origin) + start, duration=min(seconds, length - start),
                has_audio=any(stream.get("codec_type") == "audio" for stream in probe.get("streams", [])))


def build_graph(start, seconds, resolution, direction, seed, anchor=False):
    if (type(start) not in (int, float) or type(seconds) not in (int, float)
            or not 0 <= start < math.inf or not 5 <= seconds <= 15):
        raise ValueError("Use início >= 0 e duração entre 5 e 15 segundos.")
    if (type(resolution) not in (int, float) or resolution not in (480, 768)
            or type(seed) not in (int, float) or not -1 <= seed <= 2**32 - 1 or seed != int(seed)):
        raise ValueError("Use resolução 480 ou 768 e seed inteira de -1 a 2³²−1.")
    if direction is not None and not isinstance(direction, str):
        raise ValueError("A direção do OpenJutsu precisa ser texto.")
    graph = json.loads(TEMPLATE.read_text())
    graph["trim"]["inputs"].update(start_time=start, duration=seconds)
    graph["31"]["inputs"].update(resolution=int(resolution), duration_seconds=seconds)
    prompt = "Replace the selected person in <Video 1> with the character in <Picture 1>. Preserve the source performance, scene and audio timing."
    if anchor:
        prompt += " Start from the first frame in <Picture 2>."
    else:
        del graph["anchor_image"], graph["anchor_fit"], graph["803"]["inputs"]["anchor"]
        graph["803"]["inputs"]["use_anchor"] = False
    graph["801"]["inputs"].update(prompt=f"{prompt} {(direction or '').strip()[:500]}".strip(),
                                 seed=secrets.randbits(32) if seed == -1 else int(seed))
    return graph


def check_worker(session):
    from cf_seedvr2 import SERVER

    response = session.get(f"{SERVER}/system_stats", timeout=15)
    response.raise_for_status()
    devices = response.json().get("devices", [])
    if not any(device.get("type") == "cuda" and device.get("vram_total", 0) >= MIN_GPU_BYTES for device in devices):
        raise ValueError("OpenJutsu H3 precisa de um worker da classe de 96 GB para este perfil. Use a T4 para os outros apps.")


def prepare(session, graph, progress, *, video, character, anchor):
    check_worker(session)
    trim = graph["trim"]["inputs"]
    if trim["start_time"] > video_duration(str(video)) - trim["duration"] + 1e-6:
        raise ValueError("O trecho selecionado ultrapassa a duração da imagem no vídeo.")
    schemas = require_nodes(session, graph)
    for node_id, key in (("1", "unet_name"), ("4", "lora_name"), ("6", "clip_name"), ("7", "vae_name"),
                         ("8", "vae_name"), ("100", "ckpt_name"), ("850", "lora_name")):
        node = graph[node_id]
        name = node["inputs"][key]
        combo = schemas[node["class_type"]]["input"]["required"][key]
        options = combo[0] if isinstance(combo[0], list) else combo[1].get("options", [])
        if name not in options:
            raise ValueError(f"Peso ausente no worker: {name}. Veja docs/OPENJUTSU.md.")
    progress(0.12, desc="Enviando clipe e referência ao OpenJutsu")
    graph["30"]["inputs"]["file"] = upload_input(session, video)
    graph["9"]["inputs"]["image"] = upload_input(session, character)
    if anchor:
        graph["anchor_image"]["inputs"]["image"] = upload_input(session, anchor)
