"""Gera uma comparação local das tomadas do carro vermelho. Requer FFmpeg e NumPy."""
import argparse
import json
from html import escape
from pathlib import Path
from urllib.parse import quote

import coastal_take
import driver_take


def displacement(rows):
    """Stop at first clipping or tracking loss, including a cropped first frame."""
    valid = []
    for row in rows:
        if "x" not in row or row["left_edge"] or row["right_edge"]:
            break
        valid.append(row["x"])
    return dict(dx_px=round(valid[-1] - valid[0], 2) if len(valid) >= 2 else None,
                dx_q1_q17_px=round(valid[16] - valid[0], 2) if len(valid) >= 17 else None,
                tracked_frames=len(valid),
                edge_frames=sum(bool(r.get("left_edge") or r.get("right_edge")) for r in rows),
                missing_frames=sum("x" not in r for r in rows))


def analyze(folder):
    meta = folder / "run.json"
    run = json.loads(meta.read_text(encoding="utf8")) if meta.is_file() else {}
    coastal_take.review(folder, wide=True)
    driver_take.track_paint(folder)
    audit = json.loads((folder / "review.json").read_text(encoding="utf8"))
    paint = json.loads((folder / "paint.json").read_text(encoding="utf8"))
    return dict(name=folder.name, run=run, paint=displacement(paint), **audit)


def card(item):
    name = escape(item["name"])
    base = "./" + quote(item["name"], safe="")
    run, paint = item["run"], item["paint"]
    motion, quality = item["motion_review"], item["quality"]
    error = item["anchor_review"]["frames"][0]["rgb_error"]

    def field(key, unit=""):
        value = run.get(key)
        if isinstance(value, float):
            value = round(value, 2)
        return "—" if value is None else escape(str(value)) + unit

    dx = paint["dx_px"]
    common = paint["dx_q1_q17_px"]
    prior = " · execução anterior" if run.get("prior_run") else ""
    strength = f" · força {field('strength')}" if run.get("strength") is not None else ""
    observation = f"<p>{field('observation')}</p>" if run.get("observation") else ""
    trace = f'{dx:+.1f} px até Q{paint["tracked_frames"]}' if dx is not None else "Inconclusivo"
    active = f'{motion["active"]}/{motion["pairs"]}' if "active" in motion else "Indisponível"
    return f"""
<article>
<h2>{name}</h2>
<p>{field('model')} · {field('engine')} · {field('sampler')}{strength}{prior}</p>
<video muted playsinline preload="auto" aria-label="{name}" src="{base}/wan.mp4"></video>
<dl>
<dt>Passos / CFG / seed</dt><dd>{field('steps')} / {field('cfg')} / {field('seed')}</dd>
<dt>Tempo / pico de VRAM</dt><dd>{field('seconds',' s')} / {field('peak_mib',' MiB')}</dd>
<dt>Erro RGB inicial</dt><dd>{error:.2%}</dd>
<dt>Pares com movimento</dt><dd>{active}</dd>
<dt>Congelamentos / telas pretas</dt><dd>{len(quality['freeze'])} / {len(quality['black'])}</dd>
<dt>Deslocamento Q1–Q17</dt><dd>{f'{common:+.1f} px' if common is not None else 'Inconclusivo'}</dd>
<dt>Deslocamento horizontal</dt><dd>{trace}</dd>
<dt>Quadros na borda / sem sinal</dt><dd>{paint['edge_frames']} / {paint['missing_frames']}</dd>
</dl>
{observation}
<footer><a href="{base}/flux.png">Referência</a><a href="{base}/wan.mp4">Vídeo</a>
<a href="{base}/wan-30fps.jpg">Folha a 30 fps</a><a href="{base}/paint.json">Trajetória</a></footer>
</article>"""


PAGE = """<!doctype html>
<html lang="pt-BR"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Comparação de tomadas</title>
<style>
*{box-sizing:border-box}body{background:#111519;color:#eef1f5;font:16px/1.5 system-ui;margin:auto;
max-width:1500px;padding:0 3vw 3rem}p,dt{color:#c1cad2}a{color:#83dfcc}h2{margin:0}
nav,footer,section{display:flex;gap:1em;align-items:center;flex-wrap:wrap}
[hidden]{display:none}select{font:inherit;max-width:72vw;background:#1c232a;color:inherit;padding:.4em}
nav{position:sticky;top:0;z-index:1;
background:#111519;padding:1em 0}button{background:#83dfcc;border:0;border-radius:6px;
font:inherit;padding:.5em 1em}input{flex:1;min-width:5em;accent-color:#83dfcc}
main{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,460px),1fr));gap:20px}
article{background:#1c232a;border-radius:12px;padding:1em;overflow-wrap:anywhere}
video{width:100%;aspect-ratio:832/480;background:black}dl{display:grid;grid-template-columns:1fr 1fr;
gap:6px}dd{text-align:right;margin:0}footer{font-size:.9em}
</style>
<h1>Comparação de tomadas</h1>
<p>832 × 480 · 33 quadros · 16 fps · <a href="./summary.json">Resumo JSON</a></p>
<details><summary>Como interpretar as medidas</summary>
<p>Os tempos incluem as verificações da execução. A indicação de execução anterior identifica
uma tomada reaproveitada.</p>
<p>O erro RGB médio compara o primeiro quadro com a referência de cada tomada. Movimento inclui
mudanças da câmera e do fundo. Congelamentos e telas pretas contam intervalos de pelo menos 1 s.</p>
<p>O deslocamento acompanha o centro da pintura vermelha desde Q1 até antes do primeiro corte
na borda ou perda de sinal. Reflexos e oclusões podem alterar a medida. Compare intervalos iguais
e confira visualmente o motorista, as rodas e o horizonte. As folhas reamostram a 30 fps.</p></details>
"""


CONTROLS = """
<section>
<label>A <select id="left"></select></label>
<label>B <select id="right"></select></label>
<label><input type="checkbox" id="all"> Mostrar todas</label>
</section>
<nav><button id="play">Reproduzir</button>
<input id="seek" type="range" min="1" max="33" value="1" aria-label="Quadro">
<output>Q1 / 33</output></nav>
"""
SCRIPT = """
<script>
const cards = [...document.querySelectorAll('article')];
const left = document.querySelector('#left'), right = document.querySelector('#right');
const all = document.querySelector('#all');
let videos = [], master;
const play = document.querySelector('#play'), seek = document.querySelector('#seek');
function display(frame) {
  seek.value = frame;
  document.querySelector('output').textContent = 'Q' + frame + ' / 33';
}
function pause() {
  videos.forEach(v => v.pause());
  play.textContent = 'Reproduzir';
}
function jump(frame) {
  pause();
  videos.forEach(v => v.currentTime = (frame - 1) / 16);
  display(frame);
}
seek.oninput = () => jump(+seek.value);
function sync() {
  if (master.paused) return;
  display(Math.min(33, Math.floor(master.currentTime * 16) + 1));
  for (const v of videos) {
    if (Math.abs(master.currentTime - v.currentTime) > 1/16) v.currentTime = master.currentTime;
  }
}
function choose() {
  pause();
  if (master) master.onended = master.ontimeupdate = null;
  const selected = all.checked || cards.length === 1 ? cards : [cards[left.value], cards[right.value]];
  left.disabled = right.disabled = all.checked;
  cards.forEach(card => {
    card.hidden = !selected.includes(card);
    card.style.order = selected.indexOf(card);
  });
  videos = selected.map(card => card.querySelector('video'));
  master = videos[0];
  master.onended = () => jump(33);
  master.ontimeupdate = sync;
  jump(+seek.value);
}
const names = cards.map(card => card.querySelector('h2').textContent);
for (const select of [left, right]) {
  names.forEach((name, i) => select.add(new Option(name, i)));
  select.onchange = () => {
    const other = select === left ? right : left;
    if (other.value === select.value) other.value = cards.indexOf(videos[select === left ? 0 : 1].parentElement);
    choose();
  };
}
document.querySelector('section').hidden = cards.length === 1;
left.selectedIndex = Math.max(0, names.indexOf('a14-fast'));
right.selectedIndex = names.includes('q6') && names[left.selectedIndex] !== 'q6'
  ? names.indexOf('q6') : (left.selectedIndex === 0 ? 1 : 0);
all.onchange = choose;
choose();
play.onclick = async () => {
  if (!master.paused) return jump(Math.min(33, Math.floor(master.currentTime * 16) + 1));
  if (+seek.value === 33) jump(1);
  play.textContent = 'Pausar';
  try { await Promise.all(videos.map(v => v.play())); }
  catch (err) {
    if (err.name === 'AbortError') return;
    pause();
    alert('Falha de reprodução. Confira os links de vídeo.');
  }
};
</script></html>"""


def report(root):
    items = [analyze(p) for p in sorted(root.iterdir())
             if (p / "wan.mp4").is_file() and (p / "flux.png").is_file()]
    if not items:
        raise SystemExit("Nenhuma subpasta com wan.mp4 e flux.png.")
    warning = ""
    if len({i["sha256"]["flux.png"] for i in items}) > 1:
        warning = "<strong>As referências diferem. A comparação não isola o efeito do modelo.</strong>"
    html = PAGE + warning + CONTROLS + "<main>" + "".join(map(card, items)) + "</main>" + SCRIPT
    (root / "summary.json").write_text(json.dumps(items, indent=2, ensure_ascii=False), encoding="utf8")
    (root / "index.html").write_text(html, encoding="utf8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    report(parser.parse_args().folder)
