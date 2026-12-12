"""Render a small original CPU-only cinematic study, including a real chroma pass."""
from pathlib import Path
import math
import subprocess
import sys
import wave

import numpy as np
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import cf_asset_graph
import cf_chroma
import cf_cinema

OUT = ROOT / "outputs" / "sequencia-original"
BASE = OUT / "studio"
W, H, FPS = 640, 360, 24


def image(path, scene):
    yy, xx = np.mgrid[0:H, 0:W]
    glow = np.exp(-((xx - 460) ** 2 + (yy - 120) ** 2) / 21000)
    a = np.empty((H, W, 3), dtype=np.uint8)
    for c, (base, scale) in enumerate(((12, 38), (20, 42), (38, 48))):
        a[:, :, c] = np.clip(base + yy / H * 18 + glow * scale, 0, 255)
    im = Image.fromarray(a)
    d = ImageDraw.Draw(im)
    d.ellipse((385, 42, 535, 192), fill=(225, 161, 91), outline=(255, 217, 160), width=3)
    d.polygon([(0, 270), (150, 180), (245, 245), (365, 165), (640, 260), (640, 360), (0, 360)], fill=(20, 35, 49))
    d.polygon([(0, 315), (210, 245), (310, 290), (485, 220), (640, 270), (640, 360), (0, 360)], fill=(9, 20, 30))
    if scene == "close":
        d.ellipse((215, 86, 425, 296), fill=(26, 39, 46), outline=(244, 192, 118), width=5)
        d.ellipse((274, 145, 366, 237), fill=(244, 175, 89), outline=(255, 230, 177), width=4)
        d.line((320, 109, 320, 274), fill=(255, 217, 160), width=2)
        d.line((237, 191, 403, 191), fill=(255, 217, 160), width=2)
    im.save(path)


def moving_plate(path):
    command = ["ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24",
               "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-", "-c:v", "libx264", "-threads", "1",
               "-pix_fmt", "yuv420p", str(path)]
    with subprocess.Popen(command, stdin=subprocess.PIPE) as encoder:
        for frame in range(84):
            t = frame / FPS
            x = round(287 - 32 * math.cos(min(1, t / 2.7) * math.pi))
            y = round(2.5 * math.sin(t * math.tau * 1.6))
            light = math.exp(-((t - 2.8) / .23) ** 2)
            radius = round(18 + 7 * light)
            im = Image.new("RGB", (W, H), (0, 255, 0))
            draw = ImageDraw.Draw(im)
            draw.polygon([(x - 80, H), (x - 55, 215 + y), (x - 20, 184 + y), (x + 20, 184 + y),
                          (x + 55, 215 + y), (x + 80, H)], fill=(25, 35, 45))
            draw.ellipse((x - 40, 112 + y, x + 40, 192 + y), fill=(29, 42, 52), outline=(232, 191, 125), width=4)
            draw.ellipse((x - radius, 155 + y - radius, x + radius, 155 + y + radius),
                         fill=(247, round(178 + 45 * light), round(91 + 90 * light)))
            encoder.stdin.write(im.tobytes())
        encoder.stdin.close()
        if encoder.wait() != 0:
            raise RuntimeError("A codificação do plate falhou.")


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    bg = OUT / "cenario.png"
    end = OUT / "detalhe.png"
    wav = OUT / "sinal.wav"
    image(bg, "wide")
    image(end, "close")
    samples = np.arange(10 * 48000, dtype=np.float64) / 48000
    envelope = np.minimum(1, samples / 1.2) * np.minimum(1, (10 - samples) / 1.5)
    tone = envelope * (0.11 * np.sin(2 * math.pi * 110 * samples) + 0.05 * np.sin(2 * math.pi * 165 * samples))
    tone += 0.11 * np.sin(2 * math.pi * 660 * samples) * np.exp(-((samples - 5.8) / 0.25) ** 2)
    with wave.open(str(wav), "wb") as f:
        f.setnchannels(1)
        f.setsampwidth(2)
        f.setframerate(48000)
        f.writeframes((tone * 32767).astype("<i2").tobytes())
    source = OUT / "plate.mp4"
    moving_plate(source)
    composite = cf_chroma.render(str(source), str(bg), OUT, preserve_audio=False)

    def publish(path, kind, title):
        return cf_asset_graph.publish(BASE, path, [OUT], kind=kind, title=title)["version"]

    wide = publish(bg, "image", "Horizonte")
    plate = publish(source, "video", "Vigia")
    composed = cf_asset_graph.add_version(
        BASE, plate["asset_id"], composite, [OUT], producer={"kind": "script", "app": "chroma"},
        parents=[{"asset_id": version["asset_id"], "version_id": version["version_id"], "role": role}
                 for role, version in [("source", plate), ("background", wide)]],
    )["version"]
    wide_id = wide["version_id"]
    composite_id = composed["version_id"]
    close_id = publish(end, "image", "Sinal")["version_id"]
    sound_id = publish(wav, "audio", "Pulso")["version_id"]
    timeline = {"schema": "Timeline.v1", "name": "sinal-distante", "title": "Sinal distante", "fps": FPS, "size": [W, H],
                "video": [{"id": "s01", "src": wide_id, "dur": 3.5, "push": 0.04}, {"id": "s02", "src": composite_id, "dur": 3.5, "dissolve_frames": 12}, {"id": "s03", "src": close_id, "dur": 3.5, "push": 0.06, "fade_out": 0.6}],
                "audio": {"voice": [], "music": [{"src": sound_id, "at": 0}], "sfx": []},
                "captions": [{"start": 0.5, "end": 3.0, "text": "No horizonte, um sinal."}, {"start": 4.0, "end": 7.0, "text": "Alguém ainda escuta."}]}
    project = cf_cinema.create_project(BASE, "Sinal distante", timeline)
    _, files = cf_cinema.export_project(BASE, project, ["principal"], OUT, editorial=True)
    print("Project:", project["id"])
    print("Duration:", cf_cinema.duration(timeline), "seconds")
    print("Files:", *files, sep="\n")


if __name__ == "__main__":
    main()
