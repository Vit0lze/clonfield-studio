"""Build a local, frame-addressable index from the Higgsfield reference MP4s."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from functools import partial
import hashlib
from html import escape
import json
from pathlib import Path
import re
import subprocess


FPS = 30
COLUMNS = 10
ROWS = 9
FRAMES_PER_SHEET = COLUMNS * ROWS
REFERENCE_NOTES = {
    "Ddjk5fCq1VK": ("Genjutsu", "0–5 s · suporte, ventilador, chroma e cenário urbano. "
                   "7–16 s · troca de contexto em ações comparáveis e astronauta em cenário lunar. "
                   "16–34 s · mudanças de cenário, escala e figurino, com exemplos em montagem. "
                   "O espectrograma mostra menor energia nas frequências altas em torno de 17–19 s e 28–31 s."),
    "snapgram.io_c6b22l7yex6q": ("Editing Room", "0–30 s · apresentador em enquadramentos verticais alternados. "
                                "30–42 s · ambiente composto e bastidores. O trecho final mostra versões de cenário."),
    "snapgram.io_403386416890": ("MCP 2.0", "6–26 s · esboço, volume e variantes de personagem. "
                                "30–40 s · composição vertical com texto e timeline. "
                                "44–56 s · demonstração de inserção de personagem em vídeo. "
                                "72–84 s · composição, outdoor e objetos físicos."),
}


def reference_id(path):
    return path.parent.name.removeprefix("higgsfield.ai-") if path.parent.name.startswith("higgsfield.ai-") else path.stem


def read_probe(source):
    command = ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(source)]
    return json.loads(subprocess.check_output(command))


def sheets(source, target):
    target.mkdir(parents=True, exist_ok=True)
    picture = (f"fps={FPS},scale=144:152:force_original_aspect_ratio=decrease,"
               "pad=144:152:(ow-iw)/2:0,setsar=1,showinfo,"
               "drawtext=font=monospace:text='%{n}':x=4:y=h-th-3:fontsize=12:"
               "fontcolor=white:box=1:boxcolor=black@0.8,"
               f"tile={COLUMNS}x{ROWS}:padding=2:margin=2")
    command = ["ffmpeg", "-hide_banner", "-nostdin", "-y", "-nostats", "-threads", "2", "-i", str(source),
               "-map", "0:v:0", "-filter_threads", "2", "-vf", picture, "-an", "-fps_mode", "passthrough",
               "-threads", "2", "-q:v", "4", str(target / "%04d.jpg")]
    count = 0
    errors = []
    with subprocess.Popen(command, stderr=subprocess.PIPE, text=True) as proc:
        for line in proc.stderr:
            match = re.search(r"showinfo.*?\bn:\s*(\d+)\s+pts:", line)
            if match:
                count = int(match.group(1)) + 1
            elif "showinfo" not in line:
                errors.append(line.strip())
        if proc.wait() != 0 or not count:
            raise RuntimeError(f"{source.name}\n" + "\n".join(errors[-12:]))
    expected = (count + FRAMES_PER_SHEET - 1) // FRAMES_PER_SHEET
    if not all((target / f"{i:04d}.jpg").is_file() for i in range(1, expected + 1)):
        raise RuntimeError(f"Folhas incompletas: {source.name}")
    return count, expected


def audio_values(source):
    command = ["ffmpeg", "-hide_banner", "-nostats", "-i", str(source), "-map", "0:a:0",
               "-af", "ebur128=peak=true", "-f", "null", "-"]
    result = subprocess.run(command, capture_output=True, text=True, check=True)
    summary = result.stderr.rsplit("Summary:", 1)[-1]
    result = {}
    for name, field in (("integrated_lufs", "I"), ("range_lu", "LRA"), ("true_peak_dbtp", "Peak")):
        match = re.search(rf"^\s*{field}:\s+(-?\d+(?:\.\d+)?)", summary, re.MULTILINE)
        result[name] = float(match.group(1)) if match else None
    return result


def audio_figures(source, target, *, refresh=False):
    figures = {
        "onda.png": "showwavespic=s=1440x180:split_channels=1",
        "espectro.png": "showspectrumpic=s=1440x360:legend=1",
    }
    for name, graph in figures.items():
        path = target / name
        if path.is_file() and not refresh:
            continue
        temporary = path.with_suffix(".part")
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(source), "-filter_complex",
                        f"[0:a:0]{graph}[image]", "-map", "[image]", "-frames:v", "1",
                        "-threads", "1", "-c:v", "png", "-f", "image2", "-update", "1", str(temporary)],
                       check=True)
        temporary.replace(path)


def measure(source, root, output):
    ident = reference_id(source)
    target = output / ident
    receipt = target / "medicao.json"
    with source.open("rb") as data:
        digest = hashlib.file_digest(data, "sha256").hexdigest()
    if receipt.is_file():
        saved = json.loads(receipt.read_text(encoding="utf-8"))
        if (saved["source_sha256"] == digest and saved["source"] == str(source.relative_to(root))
                and all((target / f"{i:04d}.jpg").is_file() for i in range(1, saved["sheets"] + 1))):
            if ident in REFERENCE_NOTES and saved["audio"]:
                audio_figures(source, target)
            return saved
    probe = read_probe(source)
    streams = probe["streams"]
    video = next(stream for stream in streams if stream["codec_type"] == "video")
    audio = next((stream for stream in streams if stream["codec_type"] == "audio"), None)
    count, pages = sheets(source, target)
    report = dict(id=ident, source=str(source.relative_to(root)), source_sha256=digest,
                width=video["width"], height=video["height"], video_codec=video["codec_name"],
                native_avg_fps=video["avg_frame_rate"], native_frames=video.get("nb_frames"),
                duration_seconds=float(video.get("duration") or probe["format"]["duration"]),
                frames_30fps=count, sheets=pages, audio=({
                    "codec": audio["codec_name"], "channels": audio["channels"],
                    "sample_rate": int(audio["sample_rate"]), **audio_values(source),
                } if audio else None))
    pending = receipt.with_suffix(".part")
    pending.write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
    pending.replace(receipt)
    if ident in REFERENCE_NOTES and audio:
        audio_figures(source, target, refresh=True)
    return report


def html_index(reports):
    sections = []
    for report in reports:
        ident = escape(report["id"])
        audio = report["audio"]
        note = REFERENCE_NOTES.get(report["id"])
        title = f"{escape(note[0])} · {ident}" if note else ident
        annotation = f'<p>{escape(note[1])}</p>' if note else ""
        meters = (f' · áudio {audio["integrated_lufs"]} LUFS · pico {audio["true_peak_dbtp"]} dBTP' if audio else '')
        links = []
        for page in range(report["sheets"]):
            first = page * FRAMES_PER_SHEET
            last = min(first + FRAMES_PER_SHEET, report["frames_30fps"]) - 1
            links.append(f'<a href="{ident}/{page + 1:04d}.jpg">{first / FPS:.2f}–{last / FPS:.2f} s</a>')
        if note and audio:
            links.extend([f'<a href="{ident}/onda.png">Forma de onda</a>', f'<a href="{ident}/espectro.png">Espectrograma</a>'])
        sections.append(f'<details id="{ident}"><summary>{title} · {report["width"]} × {report["height"]} · '
                        f'{report["duration_seconds"]:.2f} s{meters}</summary>{annotation}<img loading="lazy" width="420" '
                        f'src="{ident}/0001.jpg" alt="Primeira folha de {ident}"><nav>{" ".join(links)}</nav></details>')
    total_frames = f'{sum(report["frames_30fps"] for report in reports):,}'.replace(",", ".")
    total_sheets = sum(report["sheets"] for report in reports)
    key_links = " · ".join(f'<a href="#{ident}">{escape(name)}</a>'
                          for ident, (name, _) in REFERENCE_NOTES.items()
                          if any(report["id"] == ident for report in reports))
    return ('''<!doctype html><html lang="pt-BR"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Higgsfield quadro a quadro</title><style>
:root{color-scheme:light dark} body{max-width:960px;margin:3rem auto;padding:0 1.4rem;font:16px/1.5 system-ui}
details{padding:.75rem 0;border-bottom:1px solid gray}summary{cursor:pointer}img{max-width:100%;height:auto;margin:.8rem 0}
nav{display:flex;gap:.65rem;flex-wrap:wrap}a{padding:.2rem}</style>
<h1>Higgsfield quadro a quadro</h1>''' + f'<p>{len(reports)} vídeos · {total_frames} quadros · {total_sheets} folhas</p>' + '''
<p>Abra um vídeo e selecione um intervalo. Cada folha contém até 90 quadros,
numerados a partir de zero no relógio de 30 fps. Para localizar um quadro, divida seu número por 30. A conversão
pode repetir ou descartar quadros da fonte. As miniaturas preservam a proporção e reduzem a resolução.</p>
<p><a href="inventario.json">Inventário com metadados e hashes das fontes</a></p>''' +
            (f'<p>{key_links}</p>' if key_links else '') +
            '''<h2>Comparação com o ClonField</h2>
<p>O chroma e as máscaras externas permitem trocar o fundo no ClonField. O OpenJutsu H3 integrado troca o
sujeito principal e usa um perfil de GPU de 96 GB. A reconstrução de câmera e a troca integral de cena continuam
sem validação nessa integração. O Blender oferece rastreamento e reconstrução de câmera.</p>
<p>Storyboard, Cinema, dissolvências, som por pistas, legendas e OTIO já cobrem etapas de produção. Ainda falta
demonstrar a continuidade de uma peça original inteira gerada pelo Studio e conferir o resultado por escuta e no
editor de destino. Os números de áudio medem a faixa final publicada. Eles não isolam locução, música ou efeitos.</p>
<p><a href="https://github.com/Comfy-Org/comfy-openjutsu/tree/70ec62df0eda7c58697ea3ac2050588513651583">OpenJutsu integrado</a>
 · <a href="https://docs.blender.org/manual/en/latest/animation/constraints/motion_tracking/camera_solver.html">Rastreamento de câmera no Blender</a></p>
<h2>Corpus local</h2>''' + "".join(sections))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    sources = sorted((path for path in args.source.rglob("*") if path.is_file() and path.suffix.lower() == ".mp4"),
                     key=lambda path: (path.parent != args.source and reference_id(path) != "Ddjk5fCq1VK", path))
    if not sources:
        parser.error("nenhum MP4 foi encontrado")
    ids = [reference_id(path) for path in sources]
    if len(set(ids)) != len(ids) or any(ident in (".", "..") or not re.fullmatch(r"[\w.-]+", ident) for ident in ids):
        parser.error("identificadores locais repetidos ou inválidos")
    reports = []
    with ThreadPoolExecutor(max_workers=2) as workers:
        for report in workers.map(partial(measure, root=args.source, output=args.output), sources):
            print(f'{report["id"]} {report["frames_30fps"]} quadros {report["sheets"]} folhas', flush=True)
            reports.append(report)
    data = dict(fps=FPS, frames_per_sheet=FRAMES_PER_SHEET, references=reports)
    (args.output / "inventario.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    (args.output / "index.html").write_text(html_index(reports), encoding="utf-8")


if __name__ == "__main__":
    main()
