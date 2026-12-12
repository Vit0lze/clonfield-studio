"""Paint ordered, frame-ranged corrections on a short binary video matte."""

import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image, ImageDraw

import cf_object_video


def validate(strokes, frames=81):
    if not isinstance(strokes, list) or not 1 <= len(strokes) <= 80:
        raise ValueError("Use de 1 a 80 traços na máscara.")
    for stroke in strokes:
        if not isinstance(stroke, dict) or stroke.keys() - {"follow"} != {"mode", "start", "end", "radius", "points"}:
            raise ValueError("Traço de máscara inválido.")
        if type(stroke.get("follow", False)) is not bool:
            raise ValueError("Traço de máscara inválido.")
        if stroke["mode"] not in ("add", "remove"):
            raise ValueError("Escolha adicionar ou remover na máscara.")
        start, end = stroke["start"], stroke["end"]
        if type(start) is not int or type(end) is not int or not 0 <= start <= end < frames:
            raise ValueError("O intervalo de quadros do traço deve estar dentro da tomada.")
        radius = stroke["radius"]
        if type(radius) not in (float, int) or not .002 <= radius <= .25:
            raise ValueError("O raio deve estar entre 0,2% e 25% do lado menor.")
        points = stroke["points"]
        if not isinstance(points, list) or not 1 <= len(points) <= 512:
            raise ValueError("Use de 1 a 512 pontos por traço.")
        for point in points:
            if (not isinstance(point, list) or len(point) != 2 or
                    not all(type(v) in (int, float) and 0 <= v <= 1 for v in point)):
                raise ValueError("Cada ponto do traço precisa de duas coordenadas entre 0 e 1.")
    return strokes


def _placed(stroke, index, centers):
    if not stroke.get("follow"):
        return stroke
    x0, y0 = centers[stroke["start"]]
    x, y = centers[index]
    return {**stroke, "points": [(a + (x - x0), b + (y - y0)) for a, b in stroke["points"]]}


def _overlay(size, active, check):
    # Mid-gray means untouched. Keep only the current interval's paint layer.
    layer = Image.new("L", size, 127)
    draw = ImageDraw.Draw(layer)
    width, height = size
    for stroke in active:
        check()
        color = 255 if stroke["mode"] == "add" else 0
        r = max(1, round(stroke["radius"] * min(size)))
        points = [(round(x * (width - 1)), round(y * (height - 1))) for x, y in stroke["points"]]
        draw.line(points, fill=color, width=2 * r + 1)
        for x, y in points:
            draw.ellipse((x - r, y - r, x + r, y + r), fill=color)
    return layer, layer.point(lambda value: 0 if value == 127 else 255)


def render(video, mask, output, strokes, progress, check):
    check()
    clip = cf_object_video.inspect(video)
    validate(strokes, clip.frames)
    check()
    if cf_object_video.inspect(mask) != clip:
        raise ValueError("A máscara precisa ter a mesma resolução, duração e taxa de quadros da tomada.")
    output = Path(output)
    if output.resolve() in (Path(video).resolve(), Path(mask).resolve()):
        raise ValueError("Grave a máscara corrigida em um novo arquivo.")
    output.parent.mkdir(parents=True, exist_ok=True)
    centers = None
    if any(s.get("follow") for s in strokes):
        from cf_matte_quality import review
        centers = review(mask, clip, check, tracking=True)["centers"]
        for stroke in strokes:
            if stroke.get("follow") and None in centers[stroke["start"]:stroke["end"]+1]:
                raise ValueError("O trecho tem máscara vazia. Desative o acompanhamento ou reduza a duração.")
    size = clip.width, clip.height
    frame_bytes = clip.width * clip.height
    ffmpeg = ["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-filter_threads", "1", "-threads", "2"]
    decode = ffmpeg + ["-i", str(mask), "-map", "0:v:0", "-vsync", "0", "-pix_fmt", "gray",
                       "-threads", "1", "-f", "rawvideo", "pipe:1"]
    with TemporaryDirectory(dir=output.parent) as folder:
        temp = Path(folder) / "mask.mp4"
        encode = ffmpeg + ["-f", "rawvideo", "-pix_fmt", "gray", "-s", f"{clip.width}x{clip.height}",
                           "-framerate", str(clip.rate), "-i", "pipe:0", "-an", "-c:v", "libx264",
                           "-crf", "8", "-threads", "2", "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(temp)]
        with subprocess.Popen(decode, stdout=subprocess.PIPE) as src, subprocess.Popen(encode, stdin=subprocess.PIPE) as dst:
            try:
                previous = []
                for index in range(clip.frames):
                    check()
                    raw = src.stdout.read(frame_bytes)
                    if len(raw) != frame_bytes:
                        raise ValueError("A máscara terminou antes do quadro esperado.")
                    frame = Image.frombytes("L", size, raw).point(lambda v: 255 if v >= 128 else 0)
                    active = [_placed(s, index, centers) for s in strokes if s["start"] <= index <= s["end"]]
                    if active:
                        if active != previous:
                            layer, coverage = _overlay(size, active, check)
                        frame.paste(layer, mask=coverage)
                    previous = active
                    dst.stdin.write(frame.tobytes())
                    progress((index + 1) / (clip.frames + 1), desc=f"Máscara · quadro {index + 1}/{clip.frames}")
                if src.stdout.read(1) or src.wait():
                    raise ValueError("Não foi possível confirmar os quadros da máscara.")
                dst.stdin.close()
                if dst.wait():
                    raise RuntimeError("Falha ao gravar a máscara corrigida.")
            finally:
                for proc in (src, dst):
                    if proc.poll() is None:
                        proc.kill()
        check()
        if cf_object_video.inspect(temp) != clip:
            raise ValueError("A correção alterou a duração ou o formato da máscara.")
        check()
        temp.replace(output)
    progress(1, desc="Máscara corrigida")
    return output


def preview_frame(paths, index):
    """Return a single pair of frame-accurate stills for browsers without H.264."""
    import base64
    from cf_finish import media_command

    if type(index) is not int or not 0 <= index < cf_object_video.MAX_FRAMES:
        raise ValueError("Quadro fora do intervalo da máscara.")
    images = []
    for path in paths:
        # Keep small and portrait inputs at their native size when possible.
        vf = f"select=eq(n\\,{index}),scale='min(1280,iw)':'min(1280,ih)':force_original_aspect_ratio=decrease:flags=area"
        if images:
            vf += ",format=gray,lut=y='if(gte(val,128),255,0)'"
        data = media_command(["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-filter_threads", "1",
                              "-threads", "2", "-i", str(path), "-map", "0:v:0", "-vf", vf, "-frames:v", "1",
                              "-threads", "1", "-c:v", "png", "-f", "image2pipe", "-"], 30, binary=True)
        if not data:
            raise ValueError("Não consegui ler o quadro solicitado.")
        images.append("data:image/png;base64," + base64.b64encode(data).decode("ascii"))
    return dict(images=images)
