"""App registry for the Studio API: field schemas that adapt to the GPU tier, plus the runners behind them."""

import hashlib
import json
import logging
import os
import random
import shutil
import time
import uuid
from functools import partial
from pathlib import Path

from PIL import Image, ImageOps

import cf_download as download
import cf_factory as factory_pipeline
import cf_finish as finish
import cf_jobs
import cf_civitai
import cf_loras
import cf_model_lab as lab
import cf_bgremove as bgremove
import cf_cast as cast
import cf_vace_review
import cf_camera_review
import cf_character as character
import cf_chroma as chroma
import cf_compare as compare
import cf_director as director
import cf_loop as loopmeter
import cf_storyboard as storyboard
import cf_openjutsu as openjutsu
import cf_refine as refine
import cf_3d as image3d
import cf_ltxv as ltxv
import cf_templates as templates
import cf_moss as moss
import cf_audio as audio
import cf_edits as edits
import cf_faceswap as faceswap
import cf_registry as registry_mod
import dataclasses
import cf_region as region
import cf_seedvr2 as seedvr2
import cf_seethrough as seethrough
import cf_upscale as upscale
import cf_object_video
import cf_wan as wan
import cf_wan_review as wan_review
import cf_workflows as workflows
from cf_jobs import JobError

ENV = {"base": Path(os.environ.get("CLONFIELD_DIR", "/content/ClonField_Lab")), "out": None, "civitai": None}


def configure(base, out_dir):
    ENV.update(base=Path(base), out=Path(out_dir), civitai=Path(base) / "civitai" / "lab")
    factory_pipeline.configure(base)


# name -> (label, where it is used, group). Order is the order of the dropdown.
ASPECT_INFO = {
    "auto": ("Auto", "Segue a 1ª referência", "Automático"),
    "1:1": ("Quadrado · 1:1", "Post, avatar, capa de álbum", "Redes sociais"),
    "4:5": ("Retrato · 4:5", "Post de feed (Instagram)", "Redes sociais"),
    "9:16": ("Vertical · 9:16", "Stories, Reels, TikTok, Shorts", "Redes sociais"),
    "1.91:1": ("Link · 1.91:1", "Prévia de link e anúncios", "Redes sociais"),
    "3:1": ("Banner · 3:1", "Capa do X e do LinkedIn", "Redes sociais"),
    "16:9": ("Paisagem · 16:9", "YouTube, TV, apresentação", "Vídeo e tela"),
    "21:9": ("Cinema · 21:9", "Ultrawide, cena de filme", "Vídeo e tela"),
    "4:3": ("Clássico · 4:3", "Slides e telas antigas", "Vídeo e tela"),
    "3:2": ("Foto · 3:2", "Câmera DSLR, impressão 10×15", "Foto e impressão"),
    "2:3": ("Pôster · 2:3", "Pinterest, pôster, capa de livro", "Foto e impressão"),
    "3:4": ("Retrato clássico · 3:4", "Retrato impresso", "Foto e impressão"),
}
RATIOS = {"auto": (0, 0), "1.91:1": (191, 100)}
ASPECTS = [(name, *(RATIOS.get(name) or tuple(int(x) for x in name.split(":")))) for name in ASPECT_INFO]
SIZE_USES = {(16, 9): "YouTube, TV, apresentação", (9, 16): "Stories, Reels, TikTok, Shorts", (1, 1): "Post, avatar",
             (4, 5): "Post de feed (Instagram)"}
QUALITIES = [("draft", "Rascunho", 512), ("standard", "Padrão", None), ("high", "Alta", None)]

# Qualitative guidance only: sizes of these checkpoints are not published in the presets.
MODEL_INFO = {
    "qwen21": dict(name="Qwen Image 2.1", tagline="Edição fiel e texto legível em imagem", weight="pesado", min_vram=24, speed=2, quality=5,
                   page="https://huggingface.co/Qwen/Qwen-Image-2.1"),
    "flux2": dict(name="FLUX.2 Klein 4B", tagline="Rápido, destilado, ótimo para iterar", weight="leve", min_vram=8, speed=5, quality=3,
                  page="https://huggingface.co/Comfy-Org/Flux-2-Klein-4B"),
    "flux3": dict(name="FLUX.3 Klein", tagline="Klein de nova geração com expansor de prompt", weight="leve", min_vram=10, speed=4, quality=4,
                  page="https://huggingface.co/black-forest-labs/flux-3-image-klein-comfy"),
    "krea2": dict(name="Krea 2", tagline="Estética autoral, base para estilos", weight="médio", min_vram=16, speed=3, quality=4,
                  page="https://huggingface.co/Comfy-Org/Krea-2"),
    "krea2-turbo": dict(name="Krea 2 Turbo", tagline="Krea 2 em poucos passos", weight="médio", min_vram=16, speed=4, quality=4,
                        page="https://huggingface.co/Comfy-Org/Krea-2"),
    "z-image": dict(name="Z-Image", tagline="Realismo limpo, ótima aderência ao prompt", weight="médio", min_vram=12, speed=3, quality=4,
                    page="https://huggingface.co/Comfy-Org/Z-Image"),
    "z-image-turbo": dict(name="Z-Image Turbo", tagline="Z-Image em 8 passos", weight="médio", min_vram=12, speed=5, quality=4,
                          page="https://huggingface.co/Comfy-Org/Z-Image-Turbo"),
    "qwen21-turbo": dict(name="Qwen Image 2.1 Turbo", tagline="Qwen 2.1 em 8 passos (receita oficial do ComfyUI)", weight="pesado", min_vram=16, speed=4, quality=4,
                         page="https://huggingface.co/Comfy-Org/Qwen-Image-2.1"),
}
IMAGE_MODELS = [key for key in MODEL_INFO if key in lab.PRESETS]


def model_card(key, tier=None, sizes=None):
    preset, info = lab.PRESETS[key], MODEL_INFO[key]
    root = lab.models_root()
    files = []
    for role, (repo, filename, *_rest) in preset.files.items():
        target = root / Path(filename).parts[-2] / Path(filename).name
        expected_size = (sizes or {}).get(f"{repo}/{filename}")
        files.append({"role": role, "name": Path(filename).name, "repo": repo,
                      "installed": lab.weight_complete(target, expected_size),
                      "size": expected_size})
    card = {"key": key, "title": info["name"], "subtitle": preset.title, "refs": preset.refs,
            "steps": preset.steps, "cfg": preset.cfg, "files": files, "installed": all(f["installed"] for f in files),
            "download_bytes": sum(f["size"] or 0 for f in files if not f["installed"]) or None,
            "size_known": all(f["size"] for f in files),
            "family": key, **info}
    if tier is not None:
        card["fits"] = tier.vram_gb >= info["min_vram"]
        card["advice"] = ("" if card["fits"] else
                          f"Recomendado ≥ {info['min_vram']} GB de VRAM; na sua placa ({tier.vram_gb:.0f} GB) usa offload e fica mais lento.")
    return card


FINAL_SIDES = {"veryhigh": 2048, "ultra": 4096}  # final file long side; generated natively only up to the tier limit


def long_side(quality, tier):
    """Long side of the *generated* image. Final sizes above the tier limit are reached by upscaling (resolution_plan)."""
    return {"draft": 512, "standard": tier.default_side}.get(quality, tier.max_side)


def reference_ratio(files):
    """Width/height of the first reference, so "auto" keeps the framing of the photo being edited."""
    for path in files or []:
        try:
            with Image.open(path) as image:
                return image.size
        except (OSError, ValueError):
            continue
    return None


def dimensions(aspect, quality, tier, files=None):
    ratio = next(((a, b) for name, a, b in ASPECTS if name == aspect), (1, 1))
    if aspect == "auto":
        ratio = reference_ratio(files) or (1, 1)
        low, high = 9 / 21, 21 / 9
        value = min(high, max(low, ratio[0] / ratio[1]))
        ratio = (value, 1)
    side = long_side(quality, tier)
    big, small = (side, side * min(ratio) / max(ratio))
    w, h = (big, small) if ratio[0] >= ratio[1] else (small, big)
    snap = lambda v: int(min(2048, max(256, round(v / 32) * 32)))
    return snap(w), snap(h)


def resolution_plan(aspect, quality, tier, files=None, gen_factor=1.0):
    """Native generation size, final delivered size and the upscale between them. Quality names the FINAL file."""
    native = dimensions(aspect, quality, tier, files)
    if gen_factor < 1 and quality in ("standard", "high"):  # "Rápido" generates smaller; final size is kept by upscaling
        native = tuple(int(max(256, round(v * gen_factor / 32) * 32)) for v in native)
        final_long = max(dimensions(aspect, quality, tier, files))
        if max(native) < final_long:
            factor = final_long / max(native)
            final = dimensions(aspect, quality, tier, files)
            return dict(native=native, final=final, scale=round(factor, 4),
                        text=f"Geração {native[0]}×{native[1]} → ampliação {factor:g}× → saída {final[0]}×{final[1]}")
    final_long = FINAL_SIDES.get(quality)
    native_long = max(native)
    if not final_long or final_long <= native_long:
        return dict(native=native, final=native, scale=1.0,
                    text=f"Geração {native[0]}×{native[1]} · sem ampliação")
    factor = final_long / native_long
    final = tuple(int(round(v * factor / 2) * 2) for v in native)
    return dict(native=native, final=final, scale=round(factor, 4),
                text=f"Geração {native[0]}×{native[1]} → ampliação {factor:g}× → saída {final[0]}×{final[1]}")


UPSCALE_METHODS = ["Auto (recomendado)", *upscale.MODELS, "Clássico (Lanczos)"]


def reach_final_size(ctx, outputs, plan, method):
    """Tiled upscale from the native result to the exact final size. Never calls a 4096 px file 'native 4K'."""
    if plan["scale"] <= 1:
        return outputs
    try:
        import torch
        device = "cuda" if torch.cuda.is_available() else "cpu"
    except ImportError:
        device = "cpu"
    chosen = method or UPSCALE_METHODS[0]
    note = ""
    if chosen.startswith("Auto"):
        chosen = "RealESRGAN_x4plus (fotografia)" if (device == "cuda" or plan["scale"] <= 2) else "Clássico (Lanczos)"
        if chosen.startswith("Clássico"):
            note = " (sem GPU: ampliação clássica em vez de Real-ESRGAN)"
    mode = "Lanczos (rápido, sem IA)" if chosen.startswith("Clássico") else chosen
    finals = []
    for index, path in enumerate(outputs):
        ctx.check()
        ctx.progress(0.9, desc=f"Ampliando {index + 1}/{len(outputs)} · {plan['text']}")
        with Image.open(path) as image:
            result = upscale.process(image.convert("RGB"), mode, plan["scale"], 128, 16, device, 0, ENV["base"], ctx.progress)
        if result.size != tuple(plan["final"]):
            result = result.resize(tuple(plan["final"]), Image.Resampling.LANCZOS)
        final = path.with_name(path.stem + f"_{plan['final'][0]}x{plan['final'][1]}.png")
        result.save(final)
        finals.append(final)
    ctx.job.update(message=f"{plan['text']} · {chosen}{note}")
    return finals


def opt(value, label, hint="", disabled=False, reason=""):
    return {"value": value, "label": label, "hint": hint, "disabled": disabled, "reason": reason}


def quality_options(tier):
    return [opt("draft", "Rascunho", "512 px · rápido"),
            opt("standard", "Padrão", f"{tier.default_side} px"),
            opt("high", "Alta", f"{tier.max_side} px", tier.max_side == tier.default_side,
                "Sua placa já roda no limite no modo Padrão."),
            opt("veryhigh", "Muito alta", "2048 px · gera até " + str(tier.max_side) + " e amplia"),
            opt("ultra", "Ultra", "4096 px · gera até " + str(tier.max_side) + " e amplia em blocos")]


def director_fields(section=None):
    """Genre plus six advanced cinema axes (cf_director). A genre fills the axes left on auto; an explicit pick wins."""
    out = []
    for axis in director.ORDER:
        label = director.AXES[axis][0]
        field = dict(id=director.field_id(axis), type="select", label=label, default=director.AUTO, advanced=axis != "genre",
                     options=[opt(value, text) for value, text in director.options(axis)])
        if section:
            field["section"] = section
        if axis == "genre":
            field["help"] = "Direção de cinema: o gênero escolhe câmera, luz e cor padrão; o que você marcar nos outros campos vale mais. Em «Automático» o pedido segue como você escreveu."
        out.append(field)
    return out


def image_fields(tier, refs_required=0, prompt_default="", prompt_label="Descreva a imagem", refs_label="Referências"):
    models = [opt(k, MODEL_INFO[k]["name"], MODEL_INFO[k]["tagline"]) for k in IMAGE_MODELS]
    default_model = "flux2" if tier.vram_gb < 16 else "qwen21"
    return [
        dict(id="prompt", section="Pedido", type="textarea", label=prompt_label, default=prompt_default, required=True, rows=4),
        dict(id="refs", section="Pedido", type="files", label=refs_label, accept="image", max=16, min=refs_required,
             help="A ordem importa: a primeira imagem é a principal."),
        dict(id="set", section="Modelo", type="set", label="Conjunto", default="Moderado", options=registry_mod.describe_sets(tier, MODEL_INFO, IMAGE_MODELS, refs_required > 0),
             help="Um pacote pronto: escolhe o modelo, quantos passos e o tamanho da geração. Rápido gasta menos tempo, Qualidade busca mais fidelidade. Em Manual você escolhe tudo."),
        dict(id="model", section="Modelo", type="model", label="Modelo", default=default_model, options=models),
        dict(id="gen_factor", type="hidden", default=1.0),
        dict(id="slots", type="hidden", default={}),
        dict(id="sampler", type="hidden", default=""), dict(id="scheduler", type="hidden", default=""),
        dict(id="aspect", section="Formato", type="chips", label="Enquadramento", default="auto",
             options=[dict(opt(n, ASPECT_INFO[n][0], ASPECT_INFO[n][1]), ratio=[a, b], group=ASPECT_INFO[n][2])
                      for n, a, b in ASPECTS]),
        dict(id="quality", section="Formato", type="chips", label="Resolução final", default="standard", options=quality_options(tier)),
        dict(id="variations", section="Formato", type="seg", label="Variações", default=1,
             options=[opt(n, str(n), "") for n in range(1, 5)], help="Quantas imagens gerar do mesmo pedido. Cada uma usa uma semente (seed) nova e roda uma depois da outra."),
        dict(id="loras", section="Estilo", type="loras", label="LoRAs", default=[], max=4, help="Ajuste a força de cada estilo."),
        dict(id="upscale_method", type="select", label="Como ampliar até a resolução final", default=UPSCALE_METHODS[0], advanced=True,
             options=[dict(opt(v, upscale.short(v)), fav_kind="upscaler") if v in upscale.MODELS else opt(v, v) for v in UPSCALE_METHODS], help="Só vale para Muito alta e Ultra. Em blocos, para caber na placa."),
        dict(id="upscale", type="select", label="Ampliar depois", default="Nenhum", advanced=True,
             options=[opt(v, v) for v in ("Nenhum", "Lanczos 2×", "Real-ESRGAN 2×")]),
        dict(id="refine", type="switch", label="Refino técnico automático", default=False, advanced=True,
             help="Confere vazio, nitidez, exposição e tamanho; corrige com filtro ou nova seed (até 2 rodadas). Não julga estética nem identidade."),
        dict(id="steps", type="slider", label="Passos", default=0, min=0, max=100, step=1, manual=True,
             help="Quantas etapas de refinamento o modelo faz. Mais passos costumam dar mais detalhe e levam mais tempo. 0 usa o recomendado do modelo."),
        dict(id="cfg", type="slider", label="CFG (fidelidade ao prompt)", default=0, min=0, max=12, step=0.1, decimals=1, manual=True,
             help="Quanto o modelo obedece ao texto. Valores altos seguem o prompt ao pé da letra, mas podem deixar a imagem artificial. 0 usa o recomendado do modelo."),
        dict(id="shift", type="slider", label="Shift (Z-Image)", default=3.0, min=0.5, max=10, step=0.1, decimals=1, manual=True,
             models=["z-image", "z-image-turbo"], help="Deslocamento do agendador. Só os modelos Z-Image usam."),
        dict(id="negative", type="textarea", label="Evitar", default="", manual=True, rows=2, help="Só tem efeito com CFG maior que 1."),
        dict(id="expand", type="switch", label="Expansor de prompt local", default=False, manual=True, models=["flux3"],
             help="FLUX.3 expande o pedido numa legenda detalhada antes de gerar."),
        dict(id="seed", type="number", label="Seed", default=-1, manual=True, help="-1 sorteia a cada geração."),
        dict(id="free_vram", type="switch", label="Liberar a VRAM ao terminar", default=False, manual=True,
             help="Descarrega os modelos do worker quando o job acaba."),
    ]


# ---------------------------------------------------------------- runners

def scaled(ctx, index, total):
    def report(fraction=None, desc=None, **_):
        base = (index + (fraction or 0)) / total
        ctx.progress(base, desc=(f"Imagem {index + 1}/{total} · {desc}" if total > 1 and desc else desc))
    return report


def collect_job(ctx, job):
    if job["status"] != "concluído":
        raise JobError(job.get("message") or "O ComfyUI não concluiu o job.", job["status"] if job["status"] in cf_jobs.FINAL else "falhou")
    folder = ctx.out_dir / job["id"]
    return [folder / name for name in job["results"] if (folder / name).is_file()]


def run_graph_images(ctx, preset, p, files, width, height, count, progress_total=None, *, records=None):
    steps = int(p.get("steps") or preset.steps)
    cfg = float(p.get("cfg") or preset.cfg)
    negative = (p.get("negative") or "").strip() if cfg > 1 else ""
    try:
        seed = wan.integer_control(p.get("seed", -1), "Seed", -1, 2**53 - count)
    except ValueError as exc:
        raise JobError(str(exc)) from None
    seed = random.randrange(2**32) if seed < 0 else seed
    loras = [item for item in (p.get("loras") or []) if item.get("name") and item.get("on", True)]
    preset = dataclasses.replace(preset, sampler=p.get("sampler") or preset.sampler, scheduler=p.get("scheduler") or preset.scheduler)
    picked = {role: key for role, key in (p.get("slots") or {}).items() if key}
    plain = {role: key[5:] for role, key in picked.items() if key.startswith("file:")}  # a file already in the worker's folder
    picked = {role: key for role, key in picked.items() if not key.startswith("file:")}
    try:
        chosen = lab.selections(ENV["civitai"], preset, picked, []) if picked else {}
    except ValueError as exc:
        raise JobError(str(exc)) from None
    expand = bool(p.get("expand")) and preset.key == "flux3"  # local prompt expander only exists for FLUX.3
    names, sources = lab.names_and_sources(preset, chosen, expand)
    for role, name in plain.items():
        folder = cf_civitai.ROLE_TYPES.get(role)
        if role not in preset.roles or not folder or Path(name).name != name or not (lab.models_root() / folder / name).is_file():
            raise JobError(f"O arquivo escolhido para {role} não está na pasta do worker.")
        names[role] = [name]
        sources[:] = [src for src in sources if src[0] != folder or src[1] != Path(preset.files.get(role, ("", ""))[1]).name]
    weights = []
    if loras:
        names["LoRA"] = []
        for item in loras:
            ctx.progress(0.02, desc=f"Preparando LoRA {item['name']}")
            path = cf_loras.ensure(ENV["base"], item["name"], ctx.progress)
            names["LoRA"].append(path.name)
            sources.append(("loras", path.name, path))
            weights.append((float(item.get("strength", 1.0)), float(item.get("clip", item.get("strength", 1.0)))))
    outputs = []
    for index in range(count):
        ctx.check()
        try:
            graph, uploads, used = lab.make_graph(preset, names, p["prompt"], negative, width, height, steps, cfg,
                                                  seed + index, files, 1.0, expand, weights,
                                                  shift=float(p.get("shift") or 3.0))
        except ValueError as exc:
            raise JobError(str(exc)) from None
        if records is not None:
            record = dict(seed=used, graph_sha256=hashlib.sha256(json.dumps(graph, sort_keys=True).encode()).hexdigest(),
                          width=width, height=height)
        prepare = partial(lab.prepare, sources=sources, uploads=uploads, pending=(), asset_directory=ENV["civitai"])
        job = workflows.run(graph, ctx.out_dir, scaled(ctx, index, count), prepare=prepare,
                            title=f"{preset.title} · seed {used}", control=ctx.control, family=preset.key)
        made = collect_job(ctx, job)
        if records is not None:
            made = [path for path in made if cf_jobs.KINDS.get(path.suffix.lower()) == "image"]
            if len(made) != 1:
                raise JobError(f"Variação {index + 1}: o worker precisa entregar exatamente uma imagem.")
            records.append(record)
        outputs.extend(made)
    if p.get("free_vram"):
        import requests
        with requests.Session() as session:
            session.trust_env = False
            workflows.free_models(session)
    return outputs


def post_upscale(ctx, outputs, choice):
    if choice == "Nenhum":
        return outputs
    mode = "Lanczos (rápido, sem IA)" if choice.startswith("Lanczos") else "RealESRGAN_x4plus (fotografia)"
    finals = []
    for index, path in enumerate(outputs):
        ctx.progress(0.9, desc=f"Ampliando {index + 1}/{len(outputs)}")
        with Image.open(path) as image:
            result = upscale.process(image.convert("RGB"), mode, 2, 128, 16, "cpu", 0, ENV["base"], ctx.progress)
        final = path.with_name(path.stem + "_2x.png")
        result.save(final)
        finals.append(final)
    return finals


def with_direction(p):
    """The job's parameters with the cinema direction (cf_director) compiled into the prompt. Untouched when every axis is on auto."""
    try:
        return {**p, "prompt": director.apply(p.get("prompt") or "", p)}
    except ValueError as exc:
        raise JobError(str(exc)) from None


def with_cast(p, ref_slots=0):
    """`@name` mentions (cf_cast) expanded into the prompt; the characters' pictures join the references while slots are free."""
    try:
        found = cast.expand(ENV["base"], p.get("prompt") or "", ref_slots)
    except ValueError as exc:
        raise JobError(str(exc)) from None
    out = {**p, "prompt": found["prompt"]}
    if found["refs"]:
        out["refs"] = [*(p.get("refs") or []), *found["refs"]]
    return out


def run_image(ctx, p, tier):
    preset = lab.PRESETS[p["model"]]
    p = with_direction(with_cast(p, max(0, preset.refs - len(p.get("refs") or []))))
    files = p.get("refs") or []
    plan = resolution_plan(p.get("aspect", "auto"), p.get("quality", "standard"), tier, files, float(p.get("gen_factor") or 1.0))
    width, height = plan["native"]
    count = max(1, min(4, int(p.get("variations", 1))))
    direct = getattr(getattr(ctx, "job", None), "app", None) == "create"
    if direct:
        records = []
        outputs = run_graph_images(ctx, preset, p, files, width, height, count, records=records)
    else:
        records = None
        outputs = run_graph_images(ctx, preset, p, files, width, height, count)
    if p.get("refine"):
        outputs = refine_outputs(ctx, preset, p, files, width, height, outputs, records=records)
    outputs = reach_final_size(ctx, outputs, plan, p.get("upscale_method"))
    outputs = post_upscale(ctx, outputs, p.get("upscale", "Nenhum"))
    if records is not None:
        for record, path in zip(records, outputs, strict=True):
            record["path"] = path.resolve().relative_to(ctx.out_dir.resolve()).as_posix()
        ctx.job.require_all_files = True
        ctx.job.update(params={**ctx.job.params, "_image_takes": records})
    return outputs


def refine_outputs(ctx, preset, p, files, width, height, outputs, *, records=None):
    """Technical gate + capped loop (cf_refine). Measurable properties only: no aesthetic/identity judgement."""
    base_seed = int(p.get("seed", -1))
    if records is None and base_seed < 0:
        base_seed = random.randrange(2**32 - 16)
    names = ["not_blank", "sharp", "exposure"]
    context = {}
    finals, notes = [], []
    for index, first in enumerate(outputs):
        pending = [first]  # the baseline was already generated; only later rounds spend GPU
        retries = {}

        def generate(params):
            if pending:
                return pending.pop()
            retry = {**p, "seed": params["seed"] % 2**53}
            if records is None:
                return run_graph_images(ctx, preset, retry, files, width, height, 1)[0]
            made = []
            result = run_graph_images(ctx, preset, retry, files, width, height, 1, records=made)[0]
            retries[result] = made[0]
            return result

        origin = records[index]["seed"] if records is not None else base_seed + index * 100
        folder = f"refino_{ctx.job.id}_{index + 1}" if records is not None else f"refino_{index + 1}"
        report = refine.refine(generate, {"seed": origin}, context, names,
                               ctx.out_dir / folder, max_rounds=2, seed_stride=2**32 if records is not None else 1)
        best = report["best"]
        finals.append(best["path"])
        if records is not None:
            selected = retries.get(best["path"], records[index])
            records[index]["refinement"] = dict(method=best["how"], seed=selected["seed"],
                                                 graph_sha256=selected["graph_sha256"])
        notes.append(f"Imagem {index + 1}: " + refine.summarize(report))
    ctx.job.update(message=" | ".join(notes)[:900])
    return finals


LIGHT_KINDS = {"point": "point light", "softbox": "large soft area light", "rim": "rim light", "spot": "focused spotlight beam"}
HUES = [(15, "red"), (40, "orange"), (65, "yellow"), (95, "lime green"), (165, "green"), (195, "cyan"), (255, "blue"),
        (290, "violet"), (330, "magenta"), (361, "red")]


def color_name(value):
    import colorsys
    value = str(value or "#ffffff").lstrip("#")
    try:
        r, g, b = (int(value[i:i + 2], 16) / 255 for i in (0, 2, 4))
    except ValueError:
        return "white"
    hue, sat, val = colorsys.rgb_to_hsv(r, g, b)
    if sat < 0.12:
        return "white" if val > 0.75 else "dim neutral"
    name = next(label for limit, label in HUES if hue * 360 < limit)
    if name == "orange" and sat < 0.6:
        name = "warm amber"
    return f"{'pale ' if sat < 0.45 else ''}{name}"


def band(value, words):
    return words[min(len(words) - 1, int(max(0.0, min(0.999, value)) * len(words)))]


def describe_light(light):
    x, y, z = (float(light.get(k, 0.5)) for k in ("x", "y", "z"))
    power = float(light.get("intensity", 70)) / 100
    soft = float(light.get("size", 50)) / 100
    kind = LIGHT_KINDS.get(light.get("kind"), LIGHT_KINDS["point"])
    place = f"{band(y, ['top', 'upper', 'middle', 'lower', 'bottom'])} {band(x, ['far left', 'left', 'center', 'right', 'far right'])} of the frame"
    depth = band(z, ["behind the subject, as a backlight", "beside the subject", "in front of the subject"])
    return (f"a {band(power, ['faint', 'soft', 'strong', 'very intense'])} {color_name(light.get('color'))} "
            f"({str(light.get('color', '#ffffff')).lower()}) {band(soft, ['hard-edged', 'medium-soft', 'very soft and diffused'])} {kind}, "
            f"{place}, {depth}")


def run_relight(ctx, p, tier):
    lights = [item for item in (p.get("lights") or []) if isinstance(item, dict)][:8]
    if not lights:
        raise JobError("Adicione pelo menos uma luz.")
    listing = "; ".join(f"{i}. {describe_light(item)}" for i, item in enumerate(lights, 1))
    notes = (p.get("prompt") or "").strip()
    prompt = ("Relight this photograph. Keep the subject, identity, pose, expression, clothing, composition, framing and "
              "background exactly as they are and change only the lighting. Add these light sources and let each one cast "
              f"physically plausible highlights, shadows, colored spill and reflections on the subject and the scene: {listing}. "
              "Blend them into one coherent natural photographic result" + (f". Scene notes: {notes}" if notes else "."))
    ctx.job.update(message=f"{len(lights)} luz(es) enviadas à IA.")
    return run_image(ctx, {**p, "prompt": prompt}, tier)


def run_benchmark(ctx, p, tier):
    """GPU benchmark: one cold run (model load included), then warm runs with fresh seeds so ComfyUI's cache cannot
    answer. Wall-clock per run; VRAM from ComfyUI's own stats right after the run. History in <base>/benchmarks.json."""
    import json as _json
    import statistics
    import requests
    preset = lab.PRESETS["flux2"]
    prompt = "A red sphere on a white table, studio light"
    plan = [("frio · 512²", 512, True), ("quente · 512² #1", 512, False), ("quente · 512² #2", 512, False),
            ("quente · 512² #3", 512, False)]
    side = min(1024, tier.max_side)
    if side > 512:
        plan.append((f"quente · {side}²", side, False))
    seeds = random.sample(range(2**31), len(plan))
    runs, last = [], []
    for index, (label, size, cold) in enumerate(plan):
        ctx.check()
        ctx.progress(index / len(plan), desc=f"Benchmark · {label}")
        begin = time.monotonic()
        last = run_graph_images(ctx, preset, {"prompt": prompt, "steps": 4, "cfg": 1, "seed": seeds[index]}, [], size, size, 1)
        seconds = time.monotonic() - begin
        vram_used = None
        try:
            stats = requests.get(f"{workflows.SERVER}/system_stats", timeout=3).json()["devices"][0]
            vram_used = round((stats["vram_total"] - stats["vram_free"]) / 1024**3, 2)
        except (requests.RequestException, KeyError, IndexError, ValueError):
            pass
        runs.append(dict(label=label, side=size, cold=cold, seconds=round(seconds, 2), vram_gb=vram_used))
    warm512 = [r["seconds"] for r in runs if not r["cold"] and r["side"] == 512]
    big = next((r for r in runs if r["side"] > 512), None)
    record = dict(time=int(time.time()), gpu=tier.gpu, vram_gb=round(tier.vram_gb, 1), tier=tier.label, model=preset.title, steps=4,
                  cold_seconds=runs[0]["seconds"], warm_seconds=round(statistics.median(warm512), 2),
                  steps_per_second=round(4 / statistics.median(warm512), 2), big=big, vram_used_gb=max((r["vram_gb"] or 0) for r in runs) or None,
                  runs=runs)
    path = ENV["base"] / "benchmarks.json"
    try:
        history = _json.loads(path.read_text())
    except (OSError, ValueError):
        history = []
    path.write_text(_json.dumps((history + [record])[-20:], ensure_ascii=False, indent=1))
    ctx.job.update(message=f"{tier.gpu}: frio {record['cold_seconds']} s · quente {record['warm_seconds']} s ({record['steps_per_second']} passos/s)"
                           + (f" · {big['side']}² em {big['seconds']} s" if big else ""))
    return last


def vram_used_gb():
    """Device memory in use right now, from ComfyUI's own stats (None when unreadable)."""
    import requests
    try:
        stats = requests.get(f"{workflows.SERVER}/system_stats", timeout=3).json()["devices"][0]
        return round((stats["vram_total"] - stats["vram_free"]) / 1024**3, 2)
    except (requests.RequestException, KeyError, IndexError, ValueError):
        return None


def run_compare_models(ctx, p, tier):
    """One brief through 2-3 image models: cold run (weights load included), then a warm run with a fresh seed; a contact sheet with the
    measured seconds per step and VRAM. Numbers come from this machine; see cf_compare."""
    try:
        keys = compare.pick_models(p.get("model_a"), p.get("model_b"), p.get("model_c"), valid=IMAGE_MODELS)
    except ValueError as exc:
        raise JobError(str(exc)) from None
    prompt = (p.get("prompt") or "").strip()
    if not prompt:
        raise JobError("Escreva o pedido que todos os modelos vão receber.")
    side = min(int(p.get("side") or 768), tier.max_side)
    seed = int(p.get("seed", -1))
    seed = random.randrange(2**31) if seed < 0 else seed
    warm = bool(p.get("warm", True))
    items = []
    for index, key in enumerate(keys):
        ctx.check()
        preset = lab.PRESETS[key]
        ctx.progress(index / len(keys), desc=f"Comparar · {MODEL_INFO[key]['name']} (frio)")
        params = {"prompt": prompt, "seed": seed + index, "free_vram": not warm}
        begin = time.monotonic()
        made = run_graph_images(ctx, preset, params, [], side, side, 1)
        cold = time.monotonic() - begin
        vram = vram_used_gb()
        hot = None
        if warm:
            ctx.progress((index + 0.5) / len(keys), desc=f"Comparar · {MODEL_INFO[key]['name']} (quente)")
            begin = time.monotonic()
            run_graph_images(ctx, preset, {**params, "seed": seed + 1000 + index, "free_vram": True}, [], side, side, 1)  # free: the next model loads from a clean slate
            hot = time.monotonic() - begin
        items.append(dict(model=key, title=MODEL_INFO[key]["name"], seed=params["seed"], cfg=preset.cfg, size=(side, side), vram_gb=vram,
                          timing=compare.measure(cold, hot, compare.steps_of(preset)), image=made[0]))
    destination = finish.output_path(ctx.out_dir, "comparacao", ".png")
    compare.sheet(items, prompt).save(destination)
    compare.append_history(ENV["base"] / "compare_models.json", compare.record(items, prompt, tier.gpu, round(tier.vram_gb, 1)))
    quickest = compare.faster(items)
    ctx.job.update(message=compare.summary_line(items) + (f" · mais rápido: {quickest[0]} ({quickest[1]}× o mais lento)" if quickest and quickest[1] else ""))
    return [destination, *[item["image"] for item in items]]


def run_view_sheet(ctx, p, chosen, keep, sizes, stem, columns):
    """One edit of the same reference per view (shared seed), then a labelled sheet. Qwen 2.1 (or its Turbo recipe) in edit mode."""
    image = (p.get("image") or [None])[0]
    if not image:
        raise JobError("Envie a imagem de partida.")
    model = p.get("model") if p.get("model") in ("qwen21", "qwen21-turbo") else "qwen21"
    size = sizes.get(p.get("size"), next(iter(sizes.values())))
    seed = int(p.get("seed", -1))
    seed = random.randrange(2**31) if seed < 0 else seed
    try:
        with Image.open(image) as opened:
            reference = character.fit(opened, size)
    except OSError as exc:
        raise JobError(f"Não consegui abrir a imagem: {exc}") from None
    folder = ctx.out_dir / "personagem"
    folder.mkdir(parents=True, exist_ok=True)
    ref_path = folder / f"ref-{ctx.job.id}.png"
    reference.save(ref_path)
    made = []
    for index, view in enumerate(chosen):
        ctx.check()
        ctx.progress(index / len(chosen), desc=f"Vista {index + 1}/{len(chosen)} · {view[1]}")
        out = run_graph_images(ctx, lab.PRESETS[model], {"prompt": character.prompt_for(view, p.get("notes"), keep), "seed": seed}, [str(ref_path)], size[0], size[1], 1)
        made.append((view[1], out[0]))
    destination = finish.output_path(ctx.out_dir, stem, ".png")
    character.sheet(made, columns=columns).save(destination)
    return [destination, *[path for _, path in made]]


def run_character_sheet(ctx, p, tier):
    try:
        chosen = character.views(p.get("set") or "turnaround")
    except ValueError as exc:
        raise JobError(str(exc)) from None
    if not (p.get("image") or [None])[0]:
        raise JobError("Envie a imagem do personagem.")
    return run_view_sheet(ctx, p, chosen, character.KEEP, character.SIZES, "folha-personagem", 4)


def run_coverage(ctx, p, tier):
    return run_view_sheet(ctx, p, character.COVERAGE, character.KEEP_SCENE, character.SCENE_SIZES, "cobertura", 3)


def plan_storyboard(p):
    """Plan outside the GPU lane; callers serialize this with other GPU owners."""
    import cf_llm
    if not cf_llm.available():
        raise JobError("O storyboard precisa do modelo local do chat para planejar. Inicie-o na célula do Colab.")
    names = [item["name"] for item in cast.load(ENV["base"])]
    try:
        shots = storyboard.plan(p.get("story") or "", int(p.get("shots") or 4), names)
        return storyboard.validate_plan({"shots": shots}, names)
    except (ValueError, TypeError, cf_llm.LLMError) as exc:
        raise JobError(str(exc)) from None


def run_storyboard(ctx, p, tier):
    """Render a previously planned and reviewed storyboard without invoking the text model."""
    names = [item["name"] for item in cast.load(ENV["base"])]
    try:
        shots = storyboard.validate_plan(p.get("shot_plan"), names)["shots"]
        model = p.get("model") or "qwen21"
        preset = lab.PRESETS.get(model)
        if preset is None:
            raise ValueError("Escolha um modelo de imagem válido.")
        refs = p.get("refs") or []
        if not isinstance(refs, list) or len(refs) > preset.refs:
            raise ValueError(f"O modelo escolhido aceita até {preset.refs} referências compartilhadas.")
        for index, shot in enumerate(shots, 1):
            found = cast.expand(ENV["base"], shot["prompt"], preset.refs - len(refs))
            if found["dropped"]:
                raise ValueError(f"Plano {index}: faltam espaços para as referências do Elenco: {', '.join(found['dropped'])}.")
    except ValueError as exc:
        raise JobError(str(exc)) from None
    seed = int(p.get("seed", -1))
    seed = random.randrange(2**31) if seed < 0 else seed
    made = []
    for index, shot in enumerate(shots):
        ctx.check()
        ctx.progress((index + 0.1) / (len(shots) + 1), desc=f"Plano {index + 1}/{len(shots)} · {shot['title']}")
        job = {k: v for k, v in p.items() if k.startswith("dir_")}
        if shot["framing"] and job.get("dir_framing", "auto") == "auto":  # an explicit framing in the form wins over the planner's
            job["dir_framing"] = shot["framing"]
        job.update(model=model, prompt=shot["prompt"], aspect=p.get("aspect") or "16:9", quality="standard", variations=1, seed=seed + index, refs=list(refs))
        out = run_image(ctx, job, tier)
        if not out:
            raise JobError(f"O plano {index + 1} não gerou imagem.")
        made.append((shot["title"], out[0]))
    ctx.progress(0.96, desc="Montando a folha e o animatic")
    sheet_path = finish.output_path(ctx.out_dir, "storyboard", ".png")
    character.sheet(made, columns=3 if len(made) > 4 else len(made)).save(sheet_path)
    results = [sheet_path]
    if p.get("animatic", True):
        try:
            results.append(storyboard.animatic([path for _, path in made], finish.output_path(ctx.out_dir, "animatic", ".mp4"), float(p.get("seconds") or 2)))
        except ValueError as exc:
            ctx.job.update(message=str(exc))
    ctx.job.update(message="Planos: " + " · ".join(f"{i}. {title}" for i, (title, _) in enumerate(made, 1)))
    return [*results, *[path for _, path in made]]


def run_region(ctx, p, tier):
    if p.get("engine") == "moss":  # same boxes, MOSS-Image's own inpainting recipe (cf_moss), instead of the cropped Qwen edit
        if (p.get("mask") or [None])[0]:
            raise JobError("O motor MOSS usa as caixas; a máscara enviada só vale no motor Qwen.")
        # the Qwen slider is the compositing blur in px; MOSS blurs its noise mask, which is wider by design
        return run_moss(ctx, {**p, "mode": "edit_boxes", "image": p.get("source"), "feather": int(p.get("feather", 8)) * 3}, tier)
    mask_path = (p.get("mask") or [None])[0]
    if not mask_path:  # boxes drawn over the picture become the mask (white = edit)
        try:
            with Image.open(p["source"][0]) as opened:
                size = ImageOps.exif_transpose(opened).size
            mask_path = save_png(edits.boxes_mask(size, p.get("boxes") or []), ctx, "mascara")
        except (OSError, ValueError) as exc:
            raise JobError(str(exc)) from None
    try:
        original, stencil, bounds, reference = region.prepare(p["source"][0], str(mask_path), int(p.get("size", 768)), int(p.get("padding", 96)))
    except (OSError, ValueError) as exc:
        raise JobError(str(exc)) from None
    content = reference.info["region_content"]
    folder = ctx.out_dir / "regiao"
    folder.mkdir(exist_ok=True)
    ref_path = folder / f"ref-{ctx.job.id}.png"
    reference.save(ref_path)
    width, height = reference.size
    outputs = run_graph_images(ctx, lab.PRESETS["qwen21"], {**p, "steps": int(p.get("steps") or 0)}, [str(ref_path)],
                               width, height, 1)
    edit = Image.open(outputs[0]).convert("RGB")
    result = region.composite(original, stencil, bounds, edit, int(p.get("feather", 8)), content=content, reference_size=reference.size)
    destination = finish.output_path(ctx.out_dir, "regiao", ".png")
    result.save(destination)
    return [destination]


def run_ltxv(ctx, p, tier):
    import requests
    image = (p.get("image") or [None])[0]
    mode = "image" if p["mode"] == wan.IMAGE_MODE else "text"
    width, height = wan.SIZES.get(p.get("size"), (768, 512)) if p.get("size") != "Personalizado" else (int(p.get("width") or 768), int(p.get("height") or 512))
    width, height = round(width / 32) * 32, round(height / 32) * 32  # LTX wants multiples of 32; the Wan presets are multiples of 16
    outputs, takes = [], []
    direct = getattr(getattr(ctx, "job", None), "app", None) in wan.APP_IDS
    try:
        fps, steps, seed, count = wan.generation_controls({"steps": 30, **p}, 24, steps=(8, 60))
        with requests.Session() as session:
            session.trust_env = False
            info = session.get(f"{workflows.SERVER}/object_info", timeout=60).json()
        graphs = [ltxv.build(info, mode, p["prompt"], float(p.get("seconds", 4)), fps, width, height, steps, float(p.get("cfg") or 3.0),
                             -1 if seed < 0 else seed + i, negative=p.get("negative") or ltxv.NEGATIVE,
                             strength=p.get("ltx_strength", ltxv.DEFAULT_STRENGTH)) for i in range(count)]
    except (ValueError, requests.RequestException) as exc:
        raise JobError(str(exc)) from None
    for index, graph in enumerate(graphs):
        ctx.check()
        spec = ltxv.I2V if mode == "image" else ltxv.T2V
        sampler = graph[spec["sampler"]]["inputs"]
        latent = graph[spec["latent"]]["inputs"]
        encoding = graph[spec["video"]]["inputs"]
        rate, frames = encoding["fps"], latent["length"]
        planned = dict(width=latent["width"], height=latent["height"], fps=rate, frames=frames, seconds=frames / rate)
        graph_hash = hashlib.sha256(json.dumps(graph, sort_keys=True).encode()).hexdigest()
        take = dict(model="ltxv-2b", seed=sampler["noise_seed"], cfg=sampler["cfg"], steps=steps,
                    requested_seconds=float(p.get("seconds", 4)), planned=planned,
                    prompt=graph[spec["positive"]]["inputs"]["text"], graph_sha256=graph_hash)
        if mode == "image":
            take["ltx_strength"] = latent["strength"]
        job = workflows.run(graph, ctx.out_dir, scaled(ctx, index, count), prepare=partial(ltxv.prepare, image=image), title=f"{p['mode']} · LTX-Video 2B", control=ctx.control, family="ltxv", stall=2400)
        files = collect_job(ctx, job)
        videos = [Path(path) for path in files if cf_jobs.KINDS.get(Path(path).suffix.lower()) == "video"]
        if len(videos) != 1:
            raise JobError(f"Variação {index + 1}: o worker precisa entregar exatamente um vídeo.")
        output = videos[0]
        outputs.append(output)
        if direct:
            take["path"] = output.resolve().relative_to(Path(ctx.out_dir).resolve()).as_posix()
            ctx.check()
            review_video_delivery(take, output, planned)
            takes.append(take)
    if takes:
        ctx.job.require_all_files = True
        ctx.job.update(params={**ctx.job.params, "_video_takes": takes})
    return outputs


def run_a14b_staged(ctx, graph, prepare, title, family="wan", *, progress=None):
    """The A14B's two experts as two ComfyUI prompts: the high-noise expert saves its latent, ComfyUI frees its memory, the low-noise expert finishes."""
    import requests
    import cf_worker
    one, two = wan.split_a14b(graph)
    url = workflows.SERVER

    progress = progress or ctx.progress

    def part(low, high):
        return lambda fraction, desc=None, **kw: progress(low + (high - low) * (fraction or 0), desc=desc)
    say = lambda text: progress(0.0, desc=text)  # noqa: E731
    # Both stages and the restart between them hold the worker as one unit: no other caller may slip a prompt in between.
    with cf_worker.hold(progress=say):
        try:
            cf_worker.restart_if_bloated(url, progress=say)  # a previous 5B job leaves the worker at 6.5-9 GB of the Colab's 12.7
        except cf_worker.WorkerUnavailable as exc:
            raise JobError(str(exc)) from None
        job = workflows.run(one, ctx.out_dir, part(0.0, 0.5), prepare=prepare, title=title + " · especialista 1/2", control=ctx.control, family=family, stall=2400)
        latents = [path for path in collect_job(ctx, job) if path.suffix == ".latent"]
        if not latents:
            raise JobError("O primeiro especialista terminou sem salvar o latente.")
        ctx.check()
        # the first expert should leave RAM before the second one loads. /free gives back only part of it (8.1 -> 3.8 GB measured); a new
        # process starts at ~1.3 GB. When the restart is impossible but the worker still answers, go on with /free and SAY so.
        if not cf_worker.restart(url, progress=lambda text: progress(0.5, desc=text)):
            if not cf_worker.up(url):
                raise JobError("O ComfyUI não voltou depois do reinício entre os dois especialistas do A14B; o latente do primeiro está salvo, "
                               "mas o segundo não pode rodar. Rode a célula do ComfyUI e envie de novo.")
            progress(0.5, desc="Não foi possível reiniciar o ComfyUI; seguindo só com /free (risco de faltar RAM no segundo especialista)")
            with requests.Session() as session:
                session.trust_env = False
                workflows.free_models(session)
        latent = latents[0]
        two["71"]["inputs"]["latent"] = latent.name
        job = workflows.run(two, ctx.out_dir, part(0.5, 1.0), prepare=prepare, title=title + " · especialista 2/2", control=ctx.control, family=family, stall=2400, files=[latent])
        return [path for path in collect_job(ctx, job) if path.suffix != ".latent"]


def review_video_delivery(take, output, planned):
    take.update(finish.compare_video_delivery(output, planned))
    if take.get("actual"):
        take["motion_review"] = loopmeter.motion_review(output, take["actual"]["frames"])


def describe_wan_take(ctx, graph, graph_hash, output, requested_seconds, model, references, preview):
    sampler, latent, encoding = (graph[node]["inputs"] for node in ("3", "55", "57"))
    fps, frames = encoding["fps"], latent["length"]
    planned = dict(width=latent["width"], height=latent["height"], fps=fps, frames=frames, seconds=frames / fps)
    take = dict(path=output.resolve().relative_to(Path(ctx.out_dir).resolve()).as_posix(), model=model,
                seed=sampler.get("seed", sampler.get("noise_seed")), cfg=sampler["cfg"], steps=sampler["steps"],
                requested_seconds=requested_seconds, planned=planned, prompt=graph["6"]["inputs"]["text"],
                graph_sha256=graph_hash)
    ctx.check()
    review_video_delivery(take, output, planned)
    actual = take.get("actual")
    if references:
        if actual is None:
            take["anchor_review"] = {"detail": "Os quadros do vídeo entregue não puderam ser confirmados."}
        else:
            try:
                review = wan_review.compare_anchors(output, actual, planned, references, preview)
            except ValueError as exc:
                take["anchor_review"] = {"detail": str(exc)}
            except OSError:
                logging.getLogger(__name__).warning("Não consegui gravar a comparação Wan.", exc_info=True)
                take["anchor_review"] = {"detail": "Não consegui gravar a comparação dos quadros."}
            else:
                if any("frame" in frame for frame in review["frames"]):
                    review["preview_path"] = preview.relative_to(ctx.out_dir).as_posix()
                take["anchor_review"] = review
    ctx.check()
    return take


def run_wan(ctx, p, tier):
    p = with_direction(with_cast(p))
    mode = p["mode"]
    image = (p.get("image") or [None])[0]
    model_key = p.get("model") or wan.DEFAULT_MODEL
    if model_key == "ltxv-2b":
        if mode == wan.FLF_MODE:
            raise JobError("«Entre dois quadros» precisa de um modelo Wan A14B; o LTX-Video não tem quadro final.")
        return run_ltxv(ctx, p, tier)
    end_image = image if p.get("loop") else (p.get("end_image") or [None])[0]
    spec = wan.MODELS.get(model_key)
    if spec is None:
        raise JobError("Escolha um modelo de vídeo da lista.")
    if spec["vram"] > tier.vram_gb + 0.5 and spec["kind"] == "a14b":
        raise JobError(f"{spec['label']} guarda ~{spec['vram']:g} GB de pesos por vez; esta placa tem {tier.vram_gb:.0f} GB. Use um modelo 5B.")
    problem = wan.memory_problem(model_key)
    if problem:
        raise JobError(problem)
    try:
        fps, steps, seed, count = wan.generation_controls(p, spec["fps"])
        seconds = float(p.get("seconds", 3))
    except (TypeError, ValueError) as exc:
        raise JobError(str(exc)) from None
    fast = bool(p.get("fast"))
    direct = getattr(ctx.job, "app", None) in wan.APP_IDS
    outputs, takes, previews = [], [], []
    for index in range(count):
        ctx.check()
        try:
            graph = wan.make_graph(model_key, mode, image, p["prompt"], p.get("negative", ""), p.get("size", next(iter(wan.SIZES))), seconds, fps,
                                   steps, float(p.get("cfg") or (5 if spec["kind"] == "5b" else 3.5)), -1 if seed < 0 else seed + index,
                                   p.get("width"), p.get("height"), tier.vram_gb, fast=fast, end_image=end_image)
        except ValueError as exc:
            raise JobError(str(exc)) from None
        if direct:
            # Preparing a worker request replaces LoadImage placeholders with random upload names.
            graph_hash = hashlib.sha256(json.dumps(graph, sort_keys=True).encode()).hexdigest()
        prepare = partial(wan.prepare, image=image, model_key=model_key, mode=mode, fast=fast, end_image=end_image)
        title = f"{mode} · {spec['label']}"
        progress = scaled(ctx, index, count)
        if spec["kind"] == "a14b":
            files = run_a14b_staged(ctx, graph, prepare, title, family=f"wan:{model_key}", progress=progress)
        else:
            job = workflows.run(graph, ctx.out_dir, progress, prepare=prepare, title=title, control=ctx.control, family=f"wan:{model_key}", stall=2400)
            files = collect_job(ctx, job)
        videos = [Path(path) for path in files if cf_jobs.KINDS.get(Path(path).suffix.lower()) == "video"]
        if len(videos) != 1:
            raise JobError(f"Variação {index + 1}: o worker precisa entregar exatamente um vídeo.")
        output = videos[0]
        outputs.append(output)
        if direct:
            references = [(role, path) for role, path in (("start", image), ("end", end_image))
                          if path and f"{role}_image" in graph["55"]["inputs"]]
            preview = output.with_name(f"wan-quadros-{uuid.uuid4().hex[:12]}.png")
            take = describe_wan_take(ctx, graph, graph_hash, output, seconds, model_key, references, preview)
            if take.get("anchor_review", {}).get("preview_path"):
                previews.append(preview)
            takes.append(take)
    if mode == wan.FLF_MODE and p.get("loop") and outputs:
        reports = []
        for index, path in enumerate(outputs):
            ctx.check()
            try:
                report = loopmeter.seam(path)
            except loopmeter.LoopError as exc:
                report = dict(verdict="não medida", label=str(exc), ratio=None)
            reports.append(report)
            if takes:
                takes[index]["loop_review"] = report
        measured = [report for report in reports if report["ratio"] is not None]
        worst = max(measured, key=lambda r: r["ratio"]) if measured else reports[0]
        status = f"Emenda do loop: {worst['verdict']} · {worst['label']}"
        if len(measured) > 1:
            status += f" (pior de {len(measured)})"
        missing = len(reports) - len(measured)
        if missing and len(reports) > 1:
            status += f" · {missing} de {len(reports)} sem medição"
        ctx.job.update(message=status)
    if takes:
        ctx.job.require_all_files = True
        ctx.job.update(params={**ctx.job.params, "_video_takes": takes})
    return outputs + previews


def edit_params(p, prompt, lora, strength, steps=None, cfg=None, sampler=None, scheduler=None):
    """The parameters run_graph_images needs for a Qwen 2.1 edit with ONE catalog LoRA switched on (never inherited from a form default)."""
    out = dict(prompt=prompt, model="qwen21", seed=int(p.get("seed", -1)), loras=[dict(name=edits.LORAS[lora], strength=strength, clip=strength, on=True)])
    for key, value in (("steps", steps), ("cfg", cfg), ("sampler", sampler), ("scheduler", scheduler)):
        if value is not None:
            out[key] = value
    return out


def save_png(image, ctx, stem):
    folder = ctx.out_dir / "edits"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{stem}-{uuid.uuid4().hex[:10]}.png"
    image.save(target)
    return target


MOSS_SIZES = {"Vertical · 768 × 1152": (768, 1152), "Horizontal · 1152 × 768": (1152, 768), "Quadrado · 1024 × 1024": (1024, 1024)}


def run_template(key):
    def run(ctx, p, tier):
        import requests
        video, image = (p.get("video") or [None])[0], (p.get("image") or [None])[0]
        try:
            with requests.Session() as session:
                session.trust_env = False
                info = session.get(f"{workflows.SERVER}/object_info", timeout=60).json()
            graph = templates.build(key, info, prompt=p.get("prompt", ""), seed=int(p.get("seed", -1)))
        except (ValueError, requests.RequestException) as exc:
            raise JobError(f"Não consegui montar o grafo: {exc}") from None
        job = workflows.run(graph, ctx.out_dir, ctx.progress, prepare=partial(templates.prepare, key=key, video=video, image=image), title=templates.TEMPLATES[key]["title"],
                            control=ctx.control, family="template", stall=5400)
        return collect_job(ctx, job)
    return run


def run_moss(ctx, p, tier):
    import requests
    mode = p.get("mode") or "generate"
    prompt, boxes = (p.get("prompt") or "").strip(), p.get("boxes") or []
    image = (p.get("image") or [None])[0]
    seed, steps = int(p.get("seed", -1)), int(p.get("steps") or (30 if mode == "edit_instruction" else 25))
    mask_path = scaled_path = None
    try:
        if mode == "generate":
            width, height = MOSS_SIZES.get(p.get("size"), (768, 1152))
            graph = moss.generate_graph(prompt, boxes, width, height, seed, steps, float(p.get("cfg") or 2.5))
        elif mode in ("edit_boxes", "edit_instruction"):
            if not image:
                raise ValueError("Envie a imagem que será editada.")
            if mode == "edit_boxes":
                with Image.open(image) as opened:
                    original = ImageOps.exif_transpose(opened).convert("RGB")
                size = moss.work_size(original.size, float(p.get("megapixels") or 1.5))
                scaled_path = save_png(original.resize(size, Image.Resampling.LANCZOS), ctx, "moss-base")
                mask_path = save_png(edits.boxes_mask(size, boxes, int(p.get("feather", 24))), ctx, "moss-mascara")
                graph = moss.edit_boxes_graph(prompt, boxes, size, "pending.png", "pending-mask.png", seed, steps, float(p.get("cfg") or 2.5))
            else:
                with requests.Session() as session:
                    session.trust_env = False
                    info = session.get(f"{workflows.SERVER}/object_info", timeout=60).json()
                graph = moss.instruction_graph(info, prompt, "pending.png", seed, steps)
        else:
            raise ValueError("Escolha um modo.")
    except (ValueError, requests.RequestException) as exc:
        raise JobError(str(exc)) from None
    job = workflows.run(graph, ctx.out_dir, ctx.progress, prepare=partial(moss.prepare, mode=mode, image=str(scaled_path or image), mask=str(mask_path) if mask_path else None),
                        title=f"MOSS · {moss.MODES[mode]}", control=ctx.control, family="moss", stall=3000)
    outputs = collect_job(ctx, job)
    return outputs


def run_image3d(ctx, p, tier):
    import requests
    image = (p.get("image") or [None])[0]
    try:
        with requests.Session() as session:
            session.trust_env = False
            info = session.get(f"{workflows.SERVER}/object_info", timeout=60).json()
        graph = image3d.build(info, p.get("engine") or "pixal3d", int(p.get("seed", -1)), int(p.get("texture") or 2048), int(p.get("faces") or 700_000))
    except (ValueError, requests.RequestException) as exc:
        raise JobError(f"Não consegui montar o grafo 3D: {exc}") from None
    job = workflows.run(graph, ctx.out_dir, ctx.progress, prepare=partial(image3d.prepare, image=image), title=f"3D · {image3d.ENGINES[p.get('engine') or 'pixal3d'][0]}",
                        control=ctx.control, family="3d", stall=3600)
    return collect_job(ctx, job)


def prepare_audio_prompt(p):
    """Use the local text model before the GPU generation job owns the worker."""
    import cf_llm

    prompt = (p.get("prompt") or "").strip()
    if not prompt:
        return prompt, False
    return audio.reprompt(prompt, p.get("category") or "SFX", cf_llm.generate)


def run_audio(ctx, p, tier):
    model_key = p.get("model") or audio.DEFAULT_MODEL
    prompt = (p.get("prompt") or "").strip()
    if p.get("reprompt"):
        if "_audio_expansion" not in p:
            raise JobError("Expanda o prompt antes da geração de áudio. No app Áudio essa etapa é automática.")
        prompt, used = p["_audio_expansion"]
        ctx.job.update(message="Prompt expandido pelo modelo local." if used else "O modelo local não respondeu: usei o seu texto como está.")
    seed = int(p.get("seed", -1))
    outputs = []
    for index in range(max(1, min(4, int(p.get("variations", 1))))):
        ctx.check()
        try:
            graph = audio.make_graph(model_key, prompt, float(p.get("seconds", 10)), -1 if seed < 0 else seed + index, p.get("format") or "mp3", int(p.get("steps", 8)))
        except ValueError as exc:
            raise JobError(str(exc)) from None
        job = workflows.run(graph, ctx.out_dir, scaled(ctx, index, max(1, min(4, int(p.get("variations", 1))))), prepare=partial(audio.prepare, model_key=model_key),
                            title=f"Áudio · {audio.MODELS[model_key]['label']}", control=ctx.control, family="audio", stall=1800)
        outputs.extend(collect_job(ctx, job))
    return outputs


def run_bfs(ctx, p, tier):
    if not p.get("consent"):
        raise JobError("Confirme que as pessoas nas fotos autorizaram o uso das imagens e dos rostos.")
    key = p.get("mode") or "bfs_head"
    if key not in edits.BFS_MODES:
        raise JobError("Escolha cabeça ou corpo.")
    with Image.open(p["scene"][0]) as opened:
        size = edits.restore_resize(opened, 2_000_000).size  # the author: scene at about 2 MP, reference smaller (the graph scales extra references itself)
    params = edit_params(p, edits.BFS_PROMPTS[key], key, 1.0)
    return run_graph_images(ctx, lab.PRESETS["qwen21"], params, [p["scene"][0], p["reference"][0]], size[0], size[1], max(1, min(4, int(p.get("variations", 1)))))


def run_faceswap(ctx, p, tier):
    if not p.get("consent"):
        raise JobError("Confirme que as pessoas nas fotos e no vídeo autorizaram o uso dos rostos.")
    target = p["target"][0]
    try:
        kind = faceswap.kind_of(target)
        suffix = ".mp4" if kind == "video" else ".png"
        output = finish.output_path(ctx.out_dir, "troca-rosto", suffix)
        enhancer = (p.get("enhancer") or "") or None
        ctx.progress(0.05, desc="Preparando o FaceFusion")
        faceswap.run(faceswap.root(ENV["base"]), p["source"], target, output, check=ctx.check, on_line=lambda line: ctx.progress(None, desc=line[:120]),
                     swapper=p.get("swapper") or "inswapper_128", enhancer=enhancer, mode=p.get("mode") or "one", order=p.get("order") or "left-right",
                     providers=("cuda",) if p.get("cuda") else ("cpu",), pixel_boost=p.get("pixel_boost") or "256x256")
    except ValueError as exc:
        raise JobError(str(exc)) from None
    return [output]


def run_outpaint(ctx, p, tier):
    source = p["image"][0]
    with Image.open(source) as opened:
        original = ImageOps.exif_transpose(opened).convert("RGB")
    try:
        plan = edits.outpaint_plan(original.size, *(int(p.get(side) or 0) for side in ("left", "top", "right", "bottom")))
    except ValueError as exc:
        raise JobError(str(exc)) from None
    canvas, _mask = edits.pad_canvas(original, plan)
    canvas_path = save_png(canvas, ctx, "canvas")
    # the author's recipe: 25 steps, CFG 1, euler / simple, LoRA 1.0, the trigger instruction first
    params = edit_params(p, edits.outpaint_prompt(p.get("scene", "")), "outpaint", 1.0, 25, 1, "euler", "simple")
    outputs = run_graph_images(ctx, lab.PRESETS["qwen21"], params, [str(canvas_path)], plan["canvas"][0], plan["canvas"][1], max(1, min(4, int(p.get("variations", 1)))))
    finals = []
    for path in outputs:
        with Image.open(path) as generated:
            finals.append(save_png(edits.stitch(original, generated, plan, int(p.get("feather", 2))), ctx, "expandida"))
    return finals


def run_restore(ctx, p, tier):
    with Image.open(p["image"][0]) as opened:
        picture = edits.restore_resize(opened)
    try:
        prompt = edits.restore_prompt(p.get("kind"))
    except ValueError as exc:
        raise JobError(str(exc)) from None
    path = save_png(picture, ctx, "restaurar")
    params = edit_params(p, prompt, "restore", edits.restore_strength(bool(p.get("blurry"))))
    return run_graph_images(ctx, lab.PRESETS["qwen21"], params, [str(path)], picture.width, picture.height, max(1, min(4, int(p.get("variations", 1)))))


def run_outfit(ctx, p, tier):
    try:
        prompt = edits.outfit_prompt(p.get("outfit"))
    except ValueError as exc:
        raise JobError(str(exc)) from None
    with Image.open(p["person"][0]) as opened:
        size = edits.restore_resize(opened, 1_500_000).size
    params = edit_params(p, prompt, "outfit", 1.0)
    return run_graph_images(ctx, lab.PRESETS["qwen21"], params, [p["person"][0], p["outfit_image"][0]], size[0], size[1], max(1, min(4, int(p.get("variations", 1)))))


def compute_device():
    """The device torch can really use in THIS process (the card's VRAM says nothing about the studio's own torch build)."""
    try:
        import torch
        return "cuda" if torch.cuda.is_available() else "cpu"
    except ImportError:
        return "cpu"


def run_upscale(ctx, p, tier):
    source = p["image"][0]
    with Image.open(source) as image:
        result = upscale.process(ImageOps.exif_transpose(image).convert("RGBA" if image.mode in ("RGBA", "LA") else "RGB"),
                                 p["mode"], float(p.get("scale", 2)), int(p.get("tile", 128)), 16,
                                 compute_device(), int(p.get("sharpen", 0)), ENV["base"], ctx.progress)
    destination = finish.output_path(ctx.out_dir, "upscale", ".png")
    result.save(destination)
    return [destination]


def run_seedvr2(ctx, p, tier):
    path = p["media"][0]
    kind = "Vídeo" if Path(path).suffix.lower() in (".mp4", ".mov", ".webm", ".mkv") else "Imagem"
    try:
        job = seedvr2.run(path, kind, p.get("model", seedvr2.DEFAULT), float(p.get("scale", 2)), int(p.get("seed", 42)),
                          seedvr2.DEFAULT_TILE, ctx.out_dir, ctx.progress, control=ctx.control)
    except (OSError, ValueError, RuntimeError) as exc:
        raise JobError(str(exc)) from None
    if not job.get("result"):
        raise JobError(job.get("error") or job["status"], job["status"] if job["status"] in cf_jobs.FINAL else "falhou")
    return [ctx.out_dir / job["id"] / job["result"]]


def run_look(ctx, p, tier):
    path, _ = finish.image_edit(p["image"][0], finish.LOOK, p["look"], float(p.get("strength", 75)), None, None,
                                p.get("format", "PNG"), ctx.out_dir)
    return [path]


BG_COLORS = {"Transparente": None, "Branco": (255, 255, 255), "Preto": (0, 0, 0), "Cinza": (128, 128, 128), "Verde (chroma)": (0, 177, 64)}


def run_removebg(ctx, p, tier):
    """U²-Net on the CPU: a transparent PNG, or the subject over a flat colour."""
    key = p.get("model") or bgremove.DEFAULT
    color = p.get("background", "Transparente")
    if color not in BG_COLORS:
        raise JobError("Escolha um fundo da lista.")
    try:
        ctx.progress(0.05, desc="Preparando o modelo de recorte")
        path = bgremove.ensure(ENV["base"], key, ctx.progress)
        ctx.progress(0.4, desc="Recortando")
        with Image.open(p["image"][0]) as opened:
            result = bgremove.remove(opened, path, BG_COLORS[color], bool(p.get("crop")), int(p.get("cutoff") or 0))
    except (ValueError, OSError, download.DownloadError) as exc:
        raise JobError(str(exc)) from None
    destination = finish.output_path(ctx.out_dir, "sem-fundo", ".png")
    result.save(destination)
    return [destination]


def run_frame(ctx, p, tier):
    path, _ = finish.image_edit(p["image"][0], finish.FRAME, None, 0, p["ratio"], p.get("fit", "Preencher"),
                                p.get("format", "PNG"), ctx.out_dir, tuple(p.get("focus") or (0.5, 0.5)))
    return [path]


def run_clip(ctx, p, tier, mode):
    video, image, _ = finish.video_edit(p["video"][0], mode, float(p.get("start", 0)), float(p.get("duration", 5)),
                                        p.get("ratio", "Original"), p.get("fit", "Preencher"), bool(p.get("mute")), ctx.out_dir)
    return [video or image]


def run_sequence(ctx, p, tier):
    path, _ = finish.video_sequence(p["videos"], p.get("order", ""), p["ratio"], p.get("fit", "Manter imagem inteira"),
                                    bool(p.get("mute")), ctx.out_dir)
    return [path]


def run_chroma(ctx, p, tier):
    ctx.progress(0.05, desc="Compondo o cenário com FFmpeg")
    preview = p.get("matte_preview", False)
    matte_video = p.get("matte_video", False)
    preserve_audio = p.get("preserve_audio", True)
    if not all(isinstance(flag, bool) for flag in (preview, matte_video, preserve_audio)):
        raise JobError("As opções de máscara e áudio precisam ser verdadeiras ou falsas.")
    timing = {}
    try:
        rendered = chroma.render(p["video"][0], p["background"][0], ctx.out_dir,
                                 similarity=p.get("similarity", 0.20), blend=p.get("blend", 0.10),
                                 despill=p.get("despill", True), control=ctx.control, key_color=p.get("key_color", "#00ff00"),
                                 matte_preview=preview, matte_video=matte_video, preserve_audio=preserve_audio,
                                 exclusion_boxes=p.get("exclusion_boxes"), timing=timing,
                                 external_matte=(p.get("external_matte") or [None])[0], background_in=p.get("background_in", 0),
                                 background_loop=p.get("background_loop", False),
                                 background_motion={**{key: p.get(f"background_{key}", default)
                                                       for key, default in chroma.BACKGROUND_MOTION.items()},
                                                    "keyframes": p.get("background_keyframes", [])})
    except ValueError as exc:
        raise JobError(str(exc)) from None
    except cf_cinema.Cancelled:
        raise JobError("Cancelado por você.", "cancelado") from None
    if ctx.job.app == "chroma":
        ctx.job.params["_chroma_timing"] = timing
    return list(rendered) if preview or matte_video else [rendered]


def run_compare(ctx, p, tier):
    _, path, _ = finish.compare_images(p["before"][0], p["after"][0], ctx.out_dir)
    return [path]


def _matte_result(ctx, video, output, clip):
    import cf_matte_quality

    ctx.check()
    if cf_object_video.inspect(output) != clip:
        raise JobError("A máscara ficou fora de sincronia com o vídeo.")
    report = cf_matte_quality.review(output, clip, ctx.check)
    try:
        report["movement"] = cf_camera_review.review(video, output, clip, ctx.check)
    except (ValueError, OSError):
        report["movement"] = {"detail": "Não foi possível medir o deslocamento."}
    ctx.job.update(params={**ctx.job.params, "_matte_review": report})
    return [output]


def run_matte_edit(ctx, p, tier):
    import cf_matte_edit

    video, mask = Path(p["video"][0]), Path(p["mask"][0])
    output = finish.output_path(ctx.out_dir, "mascara-retocada", ".mp4")
    clip = cf_object_video.inspect(video)
    cf_matte_edit.render(video, mask, output, p["strokes"], ctx.progress, ctx.check)
    return _matte_result(ctx, video, output, clip)


def run_sam2(ctx, p, tier):
    import cf_sam2
    import cf_worker
    import requests

    video = Path(p["video"][0])
    clip = cf_object_video.inspect(video)
    box = cf_object_video.selection(p.get("boxes"))
    output = finish.output_path(ctx.out_dir, "sam2-mascara", ".mp4")
    ctx.progress(0, desc="Preparando o recorte do objeto")
    with cf_worker.hold(progress=lambda text: ctx.progress(0, desc=text)):
        with requests.Session() as session:
            session.trust_env = False
            workflows.free_models(session)
        cf_sam2.run_isolated(video, output, box, clip.rate, ctx.progress, ctx.check)
    return _matte_result(ctx, video, output, clip)


def _object_result(ctx, p, output, **metadata):
    ctx.check()
    job = getattr(ctx, "job", None)
    if getattr(job, "app", None) not in ("vace", "recolor"):
        return [output]
    video, mask = Path(p["video"][0]), Path(p["mask"][0])
    preview = finish.output_path(ctx.out_dir, "revisao-objeto", ".png")
    files = [output]
    try:
        clip = cf_object_video.inspect(video)
        rows = cf_vace_review.compare(video, mask, output, clip, preview, ctx.check)
        metadata.update(rows=rows, preview_path=preview.relative_to(ctx.out_dir).as_posix())
        files.append(preview)
    except (ValueError, OSError):
        metadata["detail"] = "Não foi possível comparar os quadros."
    ctx.check()
    job.update(params={**job.params, "_object_review": metadata})
    return files


def run_recolor(ctx, p, tier):
    ctx.progress(.1, desc="Ajustando a cor dentro da máscara")
    output = finish.output_path(ctx.out_dir, "matiz", ".mp4")
    cf_object_video.recolor(p["video"][0], p["mask"][0], output, p.get("degrees", -120), p.get("saturation", 1))
    return _object_result(ctx, p, output, origin="color")


def run_vace(ctx, p, tier):
    import cf_vace
    from tempfile import TemporaryDirectory

    video, mask = Path(p["video"][0]), Path(p["mask"][0])
    clip = cf_object_video.inspect(video)
    width, height, frames = clip.model_size()
    guide = p.get("_guidance")
    if not isinstance(guide, cf_vace_review.Guidance):
        guide = cf_vace_review.resolve(ENV["base"], p)
    graph = cf_vace.make_graph(guide.prompt, p.get("negative", ""), width, height, frames, clip.rate,
                               p.get("steps", 20), p.get("cfg", 5), p.get("seed", -1),
                               reference=guide.image is not None)
    ctx.progress(.01, desc="Conferindo a máscara e o tempo dos quadros")
    with TemporaryDirectory(dir=ctx.out_dir) as temp:
        reference = digest = None
        if guide.image:
            reference = Path(temp) / "reference.png"
            digest = cf_vace_review.prepare_image(guide.image, reference, (width, height))
        source, matte = cf_object_video.aligned_inputs(video, mask, temp, clip)
        ctx.check()
        job = workflows.run(graph, ctx.out_dir, ctx.progress, prepare=partial(cf_vace.prepare, video=source, mask=matte, reference=reference),
                            title="Edição localizada · VACE", control=ctx.control, family="vace", stall=1800)
        files = collect_job(ctx, job)
        if len(files) != 1 or files[0].suffix.lower() != ".mp4":
            raise JobError("O VACE precisa entregar um vídeo MP4.")
        ctx.progress(.94, desc="Restaurando o exterior da máscara e o áudio")
        output = finish.output_path(ctx.out_dir, "vace", ".mp4")
        cf_object_video.composite(video, mask, files[0], output, clip)
    return _object_result(ctx, p, output, origin=guide.origin, names=list(guide.names),
                          reference_sha256=digest, seed=graph["17"]["inputs"]["seed"])


def run_openjutsu(ctx, p, tier):
    try:
        graph = openjutsu.build_graph(p.get("start", 0), p.get("seconds", 5), p.get("quality", 480),
                                      p.get("direction", ""), p.get("seed", -1), bool(p.get("anchor")))
    except ValueError as exc:
        raise JobError(str(exc)) from None
    prepare = partial(openjutsu.prepare, video=p["video"][0], character=p["character"][0],
                      anchor=(p.get("anchor") or [None])[0])
    job = workflows.run(graph, ctx.out_dir, ctx.progress, prepare=prepare, title="OpenJutsu H3", control=ctx.control,
                        family="openjutsu", stall=1800)
    return collect_job(ctx, job)


def run_seethrough(ctx, p, tier):
    import requests
    profile = p.get("profile") or seethrough.DEFAULT_PROFILE
    seed = int(p.get("seed", -1))
    seed = random.randrange(2**32) if seed < 0 else seed
    try:
        graph = seethrough.build_graph(profile, seed, int(p.get("steps", 30)), "pending.png", p.get("resolution") or None,
                                       bool(p.get("lama", True)), bool(p.get("split", True)))
    except ValueError as exc:
        raise JobError(str(exc)) from None
    prepare = partial(seethrough.prepare, image=p["image"][0])
    import cf_worker
    # The pack advertises its latest layers through a worker-wide log.
    with cf_worker.hold(progress=lambda text: ctx.progress(0.01, desc=text)):
        job = workflows.run(graph, ctx.out_dir, ctx.progress, prepare=prepare, title=f"Camadas · {profile}", control=ctx.control,
                            family="seethrough", stall=1800)
        outputs = collect_job(ctx, job)
        ctx.progress(0.95, desc="Montando PSD e pacote de camadas")
        try:
            with requests.Session() as session:
                session.trust_env = False
                info, layers = seethrough.fetch_layers(session, ctx.out_dir)
        except (requests.RequestException, OSError, ValueError, KeyError) as exc:
            raise JobError(f"Camadas geradas, mas o pacote não pôde ser lido do worker: {exc}") from None
    ctx.job.update(message=f"{len(layers)} camadas reais geradas (o número varia por imagem).")
    return seethrough.write_package(info, layers, ctx.out_dir / job["id"]) + [o for o in outputs if o.suffix != ".psd"]


SCENE_SIZES = {"v": (768, 1152), "l": (1152, 768), "sq": (1024, 1024)}


def scene_generator(ctx, p, tier):
    """The callback the Content Factory calls for each scene: run the Studio's own image pipeline on the local ComfyUI worker."""
    key = p.get("scene_model") or "flux2"
    preset = lab.PRESETS[key]

    def generate(prompt, shape, refs, out):
        ctx.check()
        width, height = SCENE_SIZES.get(shape, SCENE_SIZES["sq"])
        files = [str(r) for r in refs][:preset.refs] if preset.refs else []  # later scenes are edits of the first one when the model takes references
        made = run_graph_images(ctx, preset, dict(prompt=prompt, model=key, seed=int(p.get("seed", -1))), files, width, height, 1)
        shutil.copyfile(made[0], out)

    return generate


def run_factory(ctx, p, tier):
    import json as _json
    raw = (p.get("script") or "").strip()
    try:
        script = _json.loads(raw) if raw else factory_pipeline.example_script()
    except ValueError as exc:
        raise JobError(f"O roteiro não é um JSON válido: {exc}") from None
    if not isinstance(script, dict):
        raise JobError("O roteiro precisa ser um objeto JSON com as cenas.")
    script["voice"] = bool(p.get("voice"))
    if not script["voice"]:
        for beat in script.get("beats", []):
            beat.pop("vo", None)
    try:
        states = script.get("render_mode") == "states"
        identity = None
        if states:
            identity = {"model": p.get("scene_model") or "flux2", "seed": int(p.get("seed", -1))}
            factory_pipeline.set_image_generator(scene_generator(ctx, p, tier))
        slug = factory_pipeline.create(script, p.get("title") or None, job_id=ctx.job.id)
        result = factory_pipeline.run(slug, ctx.progress, cache_identity=identity, check=ctx.check)
    except JobError:
        raise
    except ValueError as exc:
        raise JobError(str(exc)) from None
    except SystemExit as exc:  # the engine reports missing tools/voices this way
        raise JobError(str(exc) or "O motor do Content Factory recusou o pedido.") from None
    except Exception as exc:
        raise JobError(f"Falha na fábrica de vídeo: {str(exc)[:600]}") from None
    finally:
        factory_pipeline.set_image_generator(None)
    if not result["video"]:
        raise JobError("A fábrica terminou sem gerar o vídeo.")
    destination = finish.output_path(ctx.out_dir, "fabrica", ".mp4")
    shutil.copyfile(result["video"], destination)
    issues = [i["message"] for i in (result["qa"] or {}).get("checks", []) if i.get("level") in ("warn", "error")] if isinstance(result["qa"], dict) else []
    ctx.job.update(message=("Controle de qualidade: " + "; ".join(issues[:4])) if issues else "Controle de qualidade sem alertas.")
    return [destination]


def run_workflow(ctx, p, tier):
    try:
        graph = workflows.read_graph(p["graph"][0])
    except (OSError, ValueError) as exc:
        raise JobError(str(exc)) from None
    job = workflows.run(graph, ctx.out_dir, ctx.progress, files=p.get("media") or None, title="Workflow API",
                        control=ctx.control, family="custom")
    return collect_job(ctx, job)


def install_model(ctx, key):
    import cf_sizes

    preset = lab.PRESETS[key]
    sizes = cf_sizes.load(ENV["base"])
    token = os.environ.get("HF_TOKEN") or None
    pending = [(role, spec) for role, spec in preset.files.items()]
    for index, (role, (repo, filename, *rest)) in enumerate(pending):
        target = lab.models_root() / Path(filename).parts[-2] / Path(filename).name
        expected_size = sizes.get(f"{repo}/{filename}")
        if target.exists() or target.is_symlink():
            if lab.weight_complete(target, expected_size):
                continue
            raise JobError(f"{target.name} está incompleto ou inválido; arquivo preservado. Verifique-o antes de tentar novamente.")
        ctx.check()
        try:
            download.fetch_hf(repo, filename, target, revision=(rest or [lab.REVISIONS.get(repo, "main")])[0], token=token,
                              progress=lambda f, desc=None, **_: ctx.progress((index + 0.5) / len(pending), desc=desc))
        except download.DownloadError as exc:
            raise JobError(str(exc)) from None
        if not lab.weight_complete(target, expected_size):
            raise JobError(f"{target.name} está incompleto ou inválido; arquivo preservado.")
        ctx.progress((index + 1) / len(pending), desc=f"{target.name} instalado")
    return cf_jobs.Effect("Modelo instalado e conferido.")


LORA_FAMILIES = {"sdxl": ["sdxl"], "sd15": ["sd15"],
                 "qwen21": ["qwen21", "qwen21-turbo"], "qwen21-turbo": ["qwen21", "qwen21-turbo"], "krea2": ["krea2", "krea2-turbo"], "krea2-turbo": ["krea2", "krea2-turbo"],
                 "flux2": ["flux2"], "flux3": ["flux3"], "z-image": ["z-image", "z-image-turbo"],
                 "z-image-turbo": ["z-image", "z-image-turbo"]}


def install_civitai_lora(ctx, family, model, version, file, expect=None):
    """Download one Civitai LoRA (SHA-256 checked) and register it in base/loras with its card data."""
    from cf_civitai import entry_for, install
    try:
        preset = lab.PRESETS[family]
        entry, record = entry_for(preset, model, version, file, expect=expect)
        ctx.progress(0.05, desc=f"Baixando {entry['title']} do Civitai")
        source = install(entry, ENV["civitai"], ctx.progress)
        card = cf_civitai.model_card(record, next(v for v in record["modelVersions"] if v["id"] == entry["version"]), [entry], preset)
        cf_loras.link_civitai(ENV["base"], entry, source, LORA_FAMILIES.get(family, [family]), card["covers"], card["page"], adult=card.get("adult", False))
    except (ValueError, KeyError, StopIteration) as exc:
        raise JobError(str(exc) or "Não foi possível instalar este LoRA.") from None
    ctx.progress(1.0, desc="LoRA instalado")
    return cf_jobs.Effect("LoRA instalado e conferido.")


def install_civitai_component(ctx, family, role, model, version, file, expect=None):
    """Download one Civitai component (VAE, encoder, upscaler, checkpoint...) SHA-256 checked, into the shared inventory."""
    from cf_civitai import entry_for, install
    try:
        entry, _record = entry_for(lab.PRESETS[family], model, version, file, role, expect=expect)
        ctx.progress(0.05, desc=f"Baixando {entry['title']} do Civitai")
        install(entry, ENV["civitai"], ctx.progress)
    except (ValueError, KeyError, StopIteration) as exc:
        raise JobError(str(exc) or "Não foi possível instalar este componente.") from None
    ctx.progress(1.0, desc=f"{role} instalado")
    return cf_jobs.Effect("Componente instalado e conferido.")


def install_upscaler(ctx, name):
    if name not in upscale.MODELS:
        raise JobError("Upscaler desconhecido.")
    ctx.progress(0.05, desc=f"Baixando {upscale.short(name)}")
    try:
        upscale.load(name, ENV["base"], ctx.progress)
    except (ValueError, download.DownloadError, OSError) as exc:
        raise JobError(str(exc)) from None
    ctx.progress(1.0, desc="Upscaler instalado")
    return cf_jobs.Effect("Upscaler instalado.")


def install_recipe_file(ctx, repo, filename):
    """Download one recipe weight (a VAE or an encoder on its own) from its pinned Hugging Face revision."""
    known = {(r, f) for preset in lab.PRESETS.values() for r, f, *_ in preset.files.values()}
    if (repo, filename) not in known:
        raise JobError("Esse arquivo não faz parte das receitas do Studio.")
    target = lab.models_root() / Path(filename).parts[-2] / Path(filename).name
    try:
        ctx.progress(0.05, desc=f"Baixando {target.name}")
        download.fetch_hf(repo, filename, target, revision=lab.REVISIONS.get(repo, "main"), token=os.environ.get("HF_TOKEN") or None, progress=ctx.progress)
    except (ValueError, download.DownloadError, OSError) as exc:
        raise JobError(str(exc)) from None
    ctx.progress(1.0, desc="Instalado")
    return cf_jobs.Effect("Arquivo da receita instalado.")


def install_lora(ctx, name):
    try:
        cf_loras.ensure(ENV["base"], name, ctx.progress)
    except (ValueError, download.DownloadError) as exc:
        raise JobError(str(exc)) from None
    return cf_jobs.Effect("LoRA instalado.")


# ---------------------------------------------------------------- registry

def sizes_options(sizes):
    """Dropdown options for named output sizes: ratio glyph, where it is used and the pixel size."""
    from math import gcd
    options = []
    for name, (w, h) in sizes.items():
        d = gcd(w, h)
        use = SIZE_USES.get((w // d, h // d), "")
        size = "" if "×" in name else f"{w} × {h}"
        options.append(dict(opt(name, name, " · ".join(x for x in (use, size) if x)), ratio=[w, h]))
    return options


class App:
    def __init__(self, id, title, group, tagline, art, runner, fields, lane="gpu", min_vram=0, note="", hidden=False, offload=False):
        self.id, self.title, self.group, self.tagline, self.art = id, title, group, tagline, art
        self.runner, self.fields, self.lane, self.min_vram, self.note, self.hidden = runner, fields, lane, min_vram, note, hidden
        self.offload = offload  # True: ComfyUI streams the weights between VRAM and RAM/disk, so a smaller card runs it slowly instead of failing

    def lane_for(self, params, bound=()):
        if self.lane == "gpu":
            return "gpu"
        if self.id == "upscale":
            mode = params.get("mode", "Lanczos (rápido, sem IA)")
            return "gpu" if "mode" in bound or not str(mode).startswith("Lanczos") else "cpu"
        if self.id == "factory":
            if "script" in bound:
                return "gpu"
            try:
                script = json.loads(params.get("script") or "{}")
            except (TypeError, ValueError):
                return "cpu"
            if isinstance(script, dict) and script.get("render_mode") == "states":
                return "gpu"
        return "cpu"

    def short(self, tier):
        return bool(self.min_vram and tier.vram_gb < self.min_vram)

    def blocked_for(self, tier):
        """Hard stop: the card is below the app's floor and the app has no offload path."""
        return self.short(tier) and not self.offload

    def describe(self, tier):
        blocked, slow = self.blocked_for(tier), self.offload and self.short(tier)
        return {"id": self.id, "title": self.title, "group": self.group, "tagline": self.tagline, "art": self.art,
                "lane": self.lane, "min_vram": self.min_vram, "note": self.note,
                "blocked": bool(blocked), "slow": bool(slow),
                "blocked_reason": (f"Precisa de uma placa com ~{self.min_vram} GB; a sua tem {tier.vram_gb:.0f} GB." if blocked else ""),
                "slow_reason": (f"Pensado para ~{self.min_vram} GB de VRAM; na sua placa ({tier.vram_gb:.0f} GB) o ComfyUI move os pesos para a RAM e o disco: funciona, mas é bem mais lento e pede RAM livre." if slow else ""),
                "fields": self.fields(tier)}


def relight_fields(tier):
    fields = image_fields(tier, 1, prompt_label="Notas de cena (opcional)", refs_label="Imagem base")
    fields[0]["required"] = False
    fields[0]["rows"] = 2
    fields[1]["max"] = 1
    fields[1]["help"] = ""
    model = next(f for f in fields if f["id"] == "model")
    model["options"] = [m for m in model["options"] if lab.PRESETS[m["value"]].refs > 0]
    model["default"] = "flux2" if tier.vram_gb < 16 else "qwen21"
    prompt, refs, *rest = fields
    return [refs, dict(id="lights", type="lights", label="Luzes", default=[], min=1, max=8), prompt, *rest]


def build_registry():
    def wan_size_options():
        named = {k: v for k, v in wan.SIZES.items() if v}
        return sizes_options(named) + [opt("Personalizado", "Personalizado", "largura e altura livres (múltiplos de 16/32)")]

    def wan_model_options(mode):
        out = []
        for key, spec in wan.MODELS.items():
            total, _missing = wan.download_gb(key, mode)
            out.append(opt(key, spec["label"], f"~{total:g} GB de pesos" + (f" · {spec['note']}" if spec["note"] else "")))
        out.append(opt("ltxv-2b", "LTX-Video 2B · v0.9.5 (cabe na T4)", f"~{ltxv.download_gb()[0]:g} GB de pesos · pede prompt longo e descritivo"))
        return out

    def wan_fields(mode, with_image, last_frame=False):
        return lambda t: [
            dict(id="mode", type="hidden", default=mode),
            *([dict(id="image", type="files", label="Quadro inicial" if last_frame else "Foto inicial", accept="image", max=1, min=1)] if with_image else []),
            *([dict(id="end_image", type="files", label="Quadro final", accept="image", max=1, min=0, help="Para gerar um loop com a referência inicial, ative a opção abaixo."),
               dict(id="loop", type="switch", label="Usar a mesma referência no início e no fim", default=False,
                    help="Ao concluir, confira a medida da emenda e compare os quadros com a referência.")] if last_frame else []),
            dict(id="prompt", type="textarea", label="Cena e movimento", default="", required=True, rows=3 if with_image else 4),
            dict(id="model", type="chips", label="Modelo", default=wan.FLF_DEFAULT if last_frame else wan.DEFAULT_MODEL,
                 options=[o for o in wan_model_options(mode) if o["value"].startswith("a14b")] if last_frame else wan_model_options(mode),
                 help="A14B é a rota de maior qualidade; o Q4_K_S rodou na T4 do Colab (12,7 GB de RAM), o Q6_K não coube lá. O 5B é o leve."),
            dict(id="size", type="chips", label="Proporção", default=next(iter(wan.SIZES)), options=wan_size_options(),
                 help=("Com Wan 5B Q6, prefira 832 × 480 para cenas horizontais. Em 512 × 288, confira se há clarões ou deformações antes de produzir mais variações."
                       if mode == wan.IMAGE_MODE else "")),
            dict(id="seconds", type="slider", label="Duração (s)", default=3, min=wan.SECONDS[0], max=wan.SECONDS[1], step=0.5,
                 help="Vira quadros pelo FPS; o Wan aceita 4n+1 quadros e o Studio arredonda."),
            dict(id="variations", type="seg", label="Variações", default=1, options=[opt(n, str(n), "") for n in range(1, 5)]),
            dict(id="width", type="number", label="Largura (Personalizado)", default=832, advanced=True, help="Só vale em «Personalizado»."),
            dict(id="height", type="number", label="Altura (Personalizado)", default=480, advanced=True),
            dict(id="fps", type="number", label="Quadros por segundo", default=0, advanced=True, help="0 usa o padrão do modelo (16 no A14B, 24 no 5B e no LTX)."),
            dict(id="negative", type="textarea", label="Evitar", default="flicker, artifacts, blurry, subtitles", advanced=True, rows=2),
            *([dict(id="ltx_strength", type="slider", label="Força da foto inicial", default=ltxv.DEFAULT_STRENGTH,
                    min=0, max=1, step=.05, advanced=True, models=["ltxv-2b"],
                    help="No LTX, 1 preserva mais a foto. Reduza para reinterpretar o primeiro quadro. O fluxo anterior usava 0,15.")]
              if with_image and not last_frame else []),
            dict(id="fast", type="switch", label="Rápido: LoRA LightX2V de 4 passos (só A14B)", default=False,
                 help="Destilação oficial do ComfyUI: 4 passos, CFG 1, shift 5 (no lugar dos 20 passos). Baixa mais 2 × 1,2 GB de LoRAs. Testado em foto para vídeo na T4 em 832 × 480 com 33 quadros."),
            dict(id="steps", type="slider", label="Passos", default=20, min=wan.STEPS[0], max=wan.STEPS[1], step=1, advanced=True),
            dict(id="cfg", type="number", label="CFG", default=0, advanced=True, help="0 usa o padrão do modelo (3,5 no A14B, 5 no 5B e 3 no LTX)."),
            dict(id="seed", type="number", label="Seed", default=-1, advanced=True),
            *director_fields()]

    return [
        App("create", "Criar imagem", "Imagem", "Do texto à imagem com o modelo que você escolher.", "image",
            run_image, lambda t: [*image_fields(t), *director_fields("Estilo")]),
        App("compare_models", "Comparar modelos", "Imagem", "O mesmo pedido em 2 ou 3 modelos, lado a lado, com segundos por passo e VRAM medidos nesta placa.", "image", run_compare_models,
            lambda t: [dict(id="prompt", type="textarea", label="Pedido (igual para todos)", default="", required=True, rows=3),
                       dict(id="model_a", type="select", label="Modelo A", default="qwen21", options=[opt(k, MODEL_INFO[k]["name"], MODEL_INFO[k]["tagline"]) for k in IMAGE_MODELS]),
                       dict(id="model_b", type="select", label="Modelo B", default="qwen21-turbo", options=[opt(k, MODEL_INFO[k]["name"], MODEL_INFO[k]["tagline"]) for k in IMAGE_MODELS]),
                       dict(id="model_c", type="select", label="Modelo C (opcional)", default="none", options=[opt("none", "Nenhum", ""), *[opt(k, MODEL_INFO[k]["name"], MODEL_INFO[k]["tagline"]) for k in IMAGE_MODELS]]),
                       dict(id="side", type="chips", label="Lado da imagem", default=768, options=[opt(n, f"{n}px", "") for n in (512, 768, 1024) if n <= t.max_side]),
                       dict(id="warm", type="switch", label="Medir também o tempo quente (roda cada modelo duas vezes)", default=True,
                            help="O tempo frio inclui carregar os pesos. O quente usa uma seed nova com os pesos já na memória e dá o segundos por passo mais justo."),
                       dict(id="seed", type="number", label="Seed", default=-1, advanced=True)],
            note="Mede tempo e VRAM desta placa; nada é estimado. Cada modelo baixa seus pesos no primeiro uso."),
        App("character_sheet", "Folha de personagem", "Identidade", "Uma imagem do personagem vira uma folha: ângulos (frente, 3/4, perfil, costas) e expressões.", "identity", run_character_sheet,
            lambda t: [dict(id="image", type="files", label="Imagem do personagem", accept="image", max=1, min=1, help="Corpo inteiro funciona melhor para os ângulos; a imagem é encaixada no quadro sem cortar."),
                       dict(id="set", type="chips", label="Vistas", default="turnaround", options=[opt(k, v[0], "") for k, v in character.SETS.items()]),
                       dict(id="notes", type="textarea", label="Detalhes a preservar (opcional)", default="", rows=2, help="Ex.: cicatriz no olho esquerdo, colar dourado."),
                       dict(id="model", type="chips", label="Modelo", default="qwen21", options=[opt("qwen21", "Qwen Image 2.1", "40 passos"), opt("qwen21-turbo", "Qwen Image 2.1 Turbo", "8 passos")]),
                       dict(id="size", type="chips", label="Quadro de cada vista", default="Vertical · 768 × 1152", options=[opt(k, k, "") for k in character.SIZES]),
                       dict(id="seed", type="number", label="Seed (igual em todas as vistas)", default=-1, advanced=True)],
            offload=True, min_vram=16,
            note="Cada vista é uma edição do mesmo personagem com o Qwen 2.1; a fidelidade entre vistas não foi medida em GPU, revise o resultado."),
        App("storyboard", "Storyboard", "Imagem", "Conte uma história: o modelo local planeja 2 a 6 planos, cada um vira imagem, e sai uma folha e um animatic.", "image", run_storyboard,
            lambda t: [dict(id="story", type="textarea", label="A história", default="", rows=5, help="Use @nome para chamar personagens do Elenco."),
                       dict(id="shot_plan", type="hidden", default=None),
                       dict(id="refs", type="files", label="Referências compartilhadas", accept="image", max=16, min=0),
                       dict(id="shots", type="seg", label="Planos", default=4, options=[opt(n, str(n), "") for n in range(storyboard.MIN_SHOTS, storyboard.MAX_SHOTS + 1)]),
                       dict(id="model", type="chips", label="Modelo de imagem", default="qwen21" if t.vram_gb >= 16 else "flux2", options=[opt(k, MODEL_INFO[k]["name"], MODEL_INFO[k]["tagline"]) for k in IMAGE_MODELS]),
                       dict(id="aspect", type="chips", label="Enquadramento", default="16:9", options=[opt(a, a, "") for a in ("16:9", "9:16", "1:1")]),
                       dict(id="animatic", type="switch", label="Montar também o animatic (vídeo mudo)", default=True),
                       dict(id="seconds", type="slider", label="Segundos por plano no animatic", default=2, min=1, max=6, step=0.5, advanced=True),
                       dict(id="seed", type="number", label="Seed", default=-1, advanced=True),
                       *director_fields()],
            note="Precisa do modelo local do chat para planejar. A qualidade do plano depende desse modelo e não foi medida."),
        App("coverage", "Cobertura de cena", "Imagem", "Uma cena vira 9 planos do mesmo momento: geral, aberto, médio, close, detalhe, sobre o ombro, baixo, alto e zenital.", "image", run_coverage,
            lambda t: [dict(id="image", type="files", label="Imagem da cena", accept="image", max=1, min=1, help="A imagem é encaixada no quadro sem cortar; cada plano é uma edição dela."),
                       dict(id="notes", type="textarea", label="Detalhes a preservar (opcional)", default="", rows=2),
                       dict(id="model", type="chips", label="Modelo", default="qwen21", options=[opt("qwen21", "Qwen Image 2.1", "40 passos"), opt("qwen21-turbo", "Qwen Image 2.1 Turbo", "8 passos")]),
                       dict(id="size", type="chips", label="Quadro de cada plano", default="Horizontal · 1152 × 768", options=[opt(k, k, "") for k in character.SCENE_SIZES]),
                       dict(id="seed", type="number", label="Seed (igual em todos os planos)", default=-1, advanced=True)],
            offload=True, min_vram=16,
            note="Nove edições do mesmo momento com o Qwen 2.1; a continuidade entre planos não foi medida em GPU, revise o resultado."),
        App("edit", "Editar com referências", "Imagem", "Mude o que importa e preserve o resto.", "image",
            run_image, lambda t: image_fields(t, 1, prompt_label="O que deve mudar?", refs_label="Imagem a editar")),
        App("relight", "Luz ambiente", "Imagem", "Posicione luzes, escolha cor e intensidade e a IA integra à foto.", "image",
            run_relight, relight_fields),
        App("portrait", "Retrato por referência", "Identidade", "Identidade da primeira imagem, pose e luz da segunda.", "identity",
            run_image, lambda t: image_fields(t, 2, lab_prompt(), "Descreva o retrato", "Pessoa e composição")),
        App("region", "Editar região", "Imagem", "Pinte uma máscara e retoque só aquela área.", "image", run_region,
            lambda t: [dict(id="source", type="files", label="Imagem original", accept="image", max=1, min=1),
                       dict(id="engine", type="chips", label="Motor", default="qwen", options=[opt("qwen", "Qwen 2.1 (padrão)", "Retoca o recorte; o texto descreve a alteração."), opt("moss", "MOSS (caixas descritas)", "Cada caixa recebe um objeto ou texto; o texto descreve a imagem inteira depois da mudança.")],
                            help="O mesmo recurso do app «Caixas (MOSS)». No MOSS, descreva cada caixa (objeto ou texto) e a imagem inteira como fica no fim."),
                       dict(id="boxes", type="boxes", label="Caixas: arraste sobre a imagem para marcar o que muda", default=[], max=edits.MAX_BOXES, detail=True),
                       dict(id="mask", type="files", label="…ou envie uma máscara (branco = editar; só no motor Qwen)", accept="image", max=1, min=0),
                       dict(id="prompt", type="textarea", label="Alteração (Qwen) ou a imagem inteira como fica (MOSS)", default="", required=True, rows=3),
                       dict(id="size", type="chips", label="Detalhe do recorte", default=768 if t.vram_gb >= 16 else 512,
                            options=[opt(s, f"{s}px") for s in region.SIZES]),
                       dict(id="padding", type="slider", label="Contexto ao redor", default=96, min=0, max=256, step=8, advanced=True),
                       dict(id="feather", type="slider", label="Suavizar borda", default=8, min=0, max=64, step=1, advanced=True)],
            min_vram=0),
        App("flf2v", "Entre dois quadros", "Vídeo", "Gere uma transição entre duas referências ou use a mesma imagem nas duas pontas para criar um loop.", "video", run_wan, wan_fields(wan.FLF_MODE, True, last_frame=True),
            note="Wan 2.2 A14B com início e fim (nó WanFirstLastFrameToVideo do ComfyUI). Grafo aceito pelo ComfyUI real; nada gerado em GPU ainda."),
        App("animate", "Foto em movimento", "Vídeo", "Anime uma foto com movimento e câmera.", "video", run_wan, wan_fields(wan.IMAGE_MODE, True),
            note="No primeiro uso o Studio baixa os pesos do modelo escolhido (o tamanho aparece em cada opção)."),
        App("text2video", "Texto em vídeo", "Vídeo", "Descreva a cena e receba um clipe.", "video", run_wan, wan_fields(wan.TEXT_MODE, False),
            note="No primeiro uso o Studio baixa os pesos do modelo escolhido (o tamanho aparece em cada opção)."),
        *[App(key, spec["title"], "Vídeo", spec["about"], "video", run_template(key),
              (lambda t: [dict(id="video", type="files", label="Vídeo com o movimento", accept="video", max=1, min=1),
                          dict(id="image", type="files", label="Foto do personagem", accept="image", max=1, min=1),
                          dict(id="prompt", type="textarea", label="Descrição (opcional)", default="", rows=3, help="Vazio mantém o texto do exemplo oficial do template."),
                          dict(id="seed", type="number", label="Seed", default=-1, advanced=True)]),
              min_vram=spec["min_vram"], offload=True, note="Workflow oficial do ComfyUI (MIT), convertido com o /object_info do worker. Modelo de 16,6 GB + codificador de 6,7 GB: precisa de uma GPU grande; grafo validado, nada gerado.")
          for key, spec in templates.TEMPLATES.items()],
        App("moss", "Caixas (MOSS)", "Imagem", "Desenhe caixas e escreva o que vai em cada uma: gere a cena inteira ou redesenhe só aquelas áreas.", "image", run_moss,
            lambda t: [dict(id="mode", type="chips", label="O que fazer", default="generate", options=[opt(k, v, "") for k, v in moss.MODES.items()]),
                       dict(id="image", type="files", label="Imagem (para editar)", accept="image", max=1, min=0, help="Só nos modos de edição."),
                       dict(id="boxes", type="boxes", label="Caixas: arraste sobre a imagem e descreva cada uma", default=[], max=edits.MAX_BOXES, detail=True),
                       dict(id="prompt", type="textarea", label="A cena inteira (como deve ficar no fim) ou a instrução", default="", required=True, rows=3),
                       dict(id="size", type="chips", label="Formato (gerar)", default="Vertical · 768 × 1152", options=[opt(k, k, "") for k in MOSS_SIZES]),
                       dict(id="megapixels", type="slider", label="Megapixels (editar)", default=1.5, min=0.5, max=2.5, step=0.25, advanced=True),
                       dict(id="feather", type="slider", label="Suavizar a borda das caixas (px)", default=24, min=0, max=128, step=4, advanced=True),
                       dict(id="steps", type="slider", label="Passos", default=25, min=8, max=60, step=1, advanced=True),
                       dict(id="cfg", type="number", label="CFG", default=2.5, advanced=True),
                       dict(id="seed", type="number", label="Seed", default=-1, advanced=True)],
            note="MOSS-Image INT8 (5,4 GB) + Qwen3.5-9B W4A8 (7,3 GB) + VAE; nós do núcleo do ComfyUI, sem pacote extra. Grafos aceitos pelo ComfyUI real; nada gerado em GPU ainda."),
        App("image3d", "Imagem para 3D", "3D", "Transforma uma foto de objeto num modelo 3D com textura (GLB), com TRELLIS.2 ou Pixal3D.", "image", run_image3d,
            lambda t: [dict(id="image", type="files", label="Foto do objeto", accept="image", max=1, min=1),
                       dict(id="engine", type="chips", label="Motor", default="pixal3d", options=[opt(k, v[0], "") for k, v in image3d.ENGINES.items()],
                            help="Cada motor baixa só os seus pesos (~6–10 GB). Workflow oficial do ComfyUI; nada foi gerado em GPU ainda."),
                       dict(id="texture", type="chips", label="Textura", default=2048, options=[opt(n, f"{n}px", "") for n in image3d.TEXTURES]),
                       dict(id="faces", type="slider", label="Faces do modelo", default=700000, min=50000, max=1500000, step=50000, advanced=True),
                       dict(id="seed", type="number", label="Seed", default=-1, advanced=True)],
            note="Montado a partir do workflow oficial do ComfyUI (MIT), convertido com o /object_info do worker. Licença dos pesos: MIT (Comfy-Org)."),
        App("audio", "Áudio", "Áudio", "Efeitos sonoros, ambientes, loops e trilhas a partir de texto (Stable Audio 3).", "video", run_audio,
            lambda t: [dict(id="prompt", type="textarea", label="Descreva o som", default="", required=True, rows=3),
                       dict(id="model", type="chips", label="Modelo", default=audio.DEFAULT_MODEL, options=[opt(k, v["label"], "roda em CPU" if v["cpu"] else "precisa de GPU") for k, v in audio.MODELS.items()],
                            help="Small roda em CPU segundo o cartão do modelo; nada disso foi medido aqui."),
                       dict(id="seconds", type="slider", label="Duração (s)", default=10, min=1, max=120, step=1, help="Small vai até 120 s; Medium até ~380 s."),
                       dict(id="reprompt", type="switch", label="Melhorar o prompt com o modelo local", default=False, help="O LLM local (Qwen3.5) transforma a ideia curta num prompt completo. Sem ele rodando, usa o seu texto."),
                       dict(id="category", type="chips", label="Categoria (para melhorar o prompt)", default="SFX", options=[opt(k, k, "") for k in audio.CATEGORIES], advanced=True),
                       dict(id="variations", type="seg", label="Variações", default=1, options=[opt(n, str(n), "") for n in range(1, 5)]),
                       dict(id="format", type="chips", label="Formato", default="mp3", options=[opt(k, k, "") for k in audio.FORMATS], advanced=True),
                       dict(id="steps", type="slider", label="Passos", default=8, min=1, max=60, step=1, advanced=True),
                       dict(id="seed", type="number", label="Seed", default=-1, advanced=True)],
            note="Baixa o checkpoint (~2,3 GB no Small) e o codificador de texto (~1,2 GB) na primeira vez. Licença dos pesos: «other» (Stability AI)."),
        App("bfs", "Trocar cabeça ou corpo (BFS)", "Identidade", "Coloca a cabeça ou o corpo de uma pessoa de referência na cena, mantendo pose, luz e fundo (LoRAs BFS no Qwen 2.1).", "identity", run_bfs,
            lambda t: [dict(id="scene", type="files", label="Cena (imagem 1: pose, luz e fundo ficam)", accept="image", max=1, min=1),
                       dict(id="reference", type="files", label="Pessoa de referência (imagem 2)", accept="image", max=1, min=1,
                            help="Funciona melhor com a pessoa de pé, de corpo inteiro, de frente, em fundo claro liso. Retrato apertado com fundo cheio piora o resultado."),
                       dict(id="mode", type="chips", label="O que trocar", default="bfs_head", options=[opt(k, v, "") for k, v in edits.BFS_MODES.items()]),
                       dict(id="consent", type="switch", label="Tenho a autorização das pessoas nas fotos", default=False, required=True,
                            help="Obrigatório. Não use com figuras públicas nem com quem não consentiu (o autor dos LoRAs pede o mesmo)."),
                       dict(id="variations", type="seg", label="Variações", default=1, options=[opt(n, str(n), "") for n in range(1, 5)]),
                       dict(id="seed", type="number", label="Seed", default=-1, advanced=True)],
            note="Usa Qwen Image 2.1 + LoRA BFS (licença MIT). Rostos menores no quadro saem menos fiéis (limitação do autor). Geração BLOQUEADO_GPU."),
        App("faceswap", "Trocar rosto", "Identidade", "Coloca o rosto de uma foto em outra foto ou vídeo (FaceFusion, roda em CPU).", "identity", run_faceswap,
            lambda t: [dict(id="source", type="files", label="Rosto de origem (quem vai aparecer)", accept="image", max=4, min=1),
                       dict(id="target", type="files", label="Foto ou vídeo de destino", accept="image,video", max=1, min=1),
                       dict(id="mode", type="chips", label="Quais rostos trocar", default="one", options=[opt(k, v, "") for k, v in faceswap.SELECTOR_MODES.items()]),
                       dict(id="enhancer", type="chips", label="Melhorar o rosto depois", default="", options=[opt("", "Não", "")] + [opt(k, v, "") for k, v in faceswap.ENHANCERS.items()]),
                       dict(id="consent", type="switch", label="Tenho a autorização das pessoas nas fotos e no vídeo", default=False, required=True,
                            help="Obrigatório. Use só com consentimento: o Studio recusa o pedido sem esta confirmação."),
                       dict(id="swapper", type="chips", label="Modelo de troca", default="inswapper_128", options=[opt(k, v, "") for k, v in faceswap.SWAPPERS.items()], advanced=True,
                            help="Só o inswapper 128 foi testado aqui; os pesos têm licenças próprias (inswapper: pesquisa/não comercial)."),
                       dict(id="order", type="chips", label="Ordem dos rostos", default="left-right", options=[opt(k, k, "") for k in faceswap.ORDERS], advanced=True),
                       dict(id="pixel_boost", type="chips", label="Pixel boost", default="256x256", options=[opt(k, k, "") for k in ("256x256", "512x512", "768x768", "1024x1024")], advanced=True),
                       dict(id="cuda", type="switch", label="Usar a GPU (onnxruntime-gpu)", default=False, advanced=True, help="Só funciona se o FaceFusion foi instalado com --cuda.")],
            lane="cpu", note="No CPU uma foto leva ~20 s depois de baixar ~1 GB de pesos na primeira vez; vídeo é lento. Licença do FaceFusion: «other» (leia LICENSE.md)."),
        App("outpaint", "Expandir imagem", "Imagem", "Estenda qualquer lado da foto; a parte original fica exatamente no lugar.", "image", run_outpaint,
            lambda t: [dict(id="image", type="files", label="Imagem", accept="image", max=1, min=1),
                       *[dict(id=side, type="slider", label=label, default=0, min=0, max=1024, step=32, help="Pixels a acrescentar deste lado (múltiplos de 32).")
                         for side, label in (("left", "Esquerda"), ("top", "Em cima"), ("right", "Direita"), ("bottom", "Embaixo"))],
                       dict(id="scene", type="textarea", label="O que há na cena (opcional)", default="", rows=2, help="Vira «Scene: …» depois da instrução do LoRA."),
                       dict(id="variations", type="seg", label="Variações", default=1, options=[opt(n, str(n), "") for n in range(1, 5)]),
                       dict(id="feather", type="slider", label="Suavizar a emenda (px)", default=2, min=0, max=16, step=1, advanced=True),
                       dict(id="seed", type="number", label="Seed", default=-1, advanced=True)],
            note="Usa Qwen Image 2.1 + LoRA Outpaint v2 (licença «other» no Hugging Face: confira o cartão). O Qwen é pesado; na T4 depende de offload e não foi medido."),
        App("restore", "Restaurar foto", "Imagem", "Tira desfoque, ruído, riscos e poeira sem inventar detalhes.", "image", run_restore,
            lambda t: [dict(id="image", type="files", label="Foto", accept="image", max=1, min=1),
                       dict(id="kind", type="chips", label="Tipo", default=next(iter(edits.RESTORE_PROMPTS)), options=[opt(k, k, "") for k in edits.RESTORE_PROMPTS]),
                       dict(id="blurry", type="switch", label="Foto desfocada, tremida ou quadro de vídeo", default=False, help="Usa a LoRA com força 0,5 em vez de 1,0."),
                       dict(id="variations", type="seg", label="Variações", default=1, options=[opt(n, str(n), "") for n in range(1, 5)]),
                       dict(id="seed", type="number", label="Seed", default=-1, advanced=True)],
            note="Usa Qwen Image 2.1 + LoRA Restore. A foto é levada a ~2 megapixels antes."),
        App("outfit", "Trocar roupa", "Identidade", "A pessoa recebe a roupa de outra foto; o resto fica como estava.", "identity", run_outfit,
            lambda t: [dict(id="person", type="files", label="Pessoa", accept="image", max=1, min=1),
                       dict(id="outfit_image", type="files", label="Foto da roupa", accept="image", max=1, min=1),
                       dict(id="outfit", type="text", label="Roupa, em poucas palavras", default="", required=True, help="Ex.: casaco de couro preto."),
                       dict(id="variations", type="seg", label="Variações", default=1, options=[opt(n, str(n), "") for n in range(1, 5)]),
                       dict(id="seed", type="number", label="Seed", default=-1, advanced=True)],
            note="Usa Qwen Image 2.1 + LoRA Outfit Swap Consistency."),
        App("upscale", "Ampliar imagem", "Melhorar", "Lanczos ou Real-ESRGAN, sem esperar o ComfyUI.", "upscale", run_upscale,
            lambda t: [dict(id="image", type="files", label="Imagem", accept="image", max=1, min=1),
                       dict(id="mode", type="chips", label="Método", default="Lanczos (rápido, sem IA)",
                            options=[opt("Lanczos (rápido, sem IA)", "Lanczos", "instantâneo")] + [dict(opt(k, upscale.short(k), f"{v['use']} · {v['license']}"), fav_kind="upscaler") for k, v in upscale.MODELS.items()]),
                       dict(id="scale", type="slider", label="Escala", default=2, min=1, max=4, step=0.5),
                       dict(id="tile", type="slider", label="Bloco", default=128 if t.vram_gb < 16 else 256, min=64, max=512, step=32, advanced=True),
                       dict(id="sharpen", type="slider", label="Nitidez", default=0, min=0, max=200, step=10, advanced=True)],
            lane="cpu"),
        App("seedvr2", "Restaurar com SeedVR2", "Melhorar", "Recupere detalhe em imagem ou clipe curto.", "upscale", run_seedvr2,
            lambda t: [dict(id="media", type="files", label="Imagem ou vídeo (até 2 s)", accept="image,video", max=1, min=1),
                       dict(id="model", type="select", label="Modelo", default=seedvr2.LIGHT if t.vram_gb < 24 else seedvr2.DEFAULT,
                            options=[opt(k, k) for k in seedvr2.PROFILES]),
                       dict(id="scale", type="slider", label="Escala", default=2, min=1, max=4, step=0.25),
                       dict(id="seed", type="number", label="Seed", default=42, advanced=True)]),
        App("seethrough", "Camadas de anime", "Editar", "Ilustração anime em camadas reais com transparência, profundidade e PSD.", "layers", run_seethrough,
            lambda t: [dict(id="image", type="files", label="Ilustração anime", accept="image", max=1, min=1),
                       dict(id="profile", type="select", label="Perfil de memória", default=seethrough.DEFAULT_PROFILE,
                            options=[opt(k, k, f"Estimativa do autor: {v['claim']} de VRAM (não medido aqui)") for k, v in seethrough.PROFILES.items()]),
                       dict(id="steps", type="slider", label="Passos", default=30, min=10, max=60, step=1, advanced=True),
                       dict(id="resolution", type="slider", label="Resolução (px)", default=1024, min=512, max=1536, step=64, advanced=True),
                       dict(id="split", type="switch", label="Separar olhos, orelhas e mãos em esquerda/direita", default=True, advanced=True),
                       dict(id="lama", type="switch", label="Preencher cabelo com LaMa", default=True, advanced=True),
                       dict(id="seed", type="number", label="Seed (-1 = aleatória)", default=-1, advanced=True)],
            min_vram=8, note="Camadas por imagem variam; o app não promete um número fixo. Pesos LayerDiff: licença OpenRAIL++."),
        App("factory", "Fábrica de vídeo", "Vídeo", "Transforme um roteiro em vídeo vertical, com cenas desenhadas ou geradas e narração opcional.", "workflow", run_factory,
            lambda t: [dict(id="script", type="textarea", label="Roteiro (JSON de beats)", default="", rows=10,
                            help="Vazio usa o exemplo «What if the Sun went out?» (modo desenhado, sem gerar imagens)."),
                       dict(id="title", type="text", label="Nome do episódio", default="", advanced=True),
                       dict(id="scene_model", type="chips", label="Modelo das cenas (modo «states»)", default="flux2", options=[opt(k, k, "") for k in ("flux2", "qwen21", "flux3", "krea2", "z-image")], advanced=True,
                            help="Só vale quando o roteiro usa render_mode «states»: cada cena é gerada pelo ComfyUI local. No modo desenhado nenhuma imagem é gerada."),
                       dict(id="seed", type="number", label="Seed das cenas", default=-1, advanced=True),
                       dict(id="voice", type="switch", label="Narração", default=True,
                            help="Kokoro (CPU, inglês e outros) + Whisper alinham a fala às legendas. Baixa ~270 MB na primeira vez. Desligada, o vídeo sai mudo.")],
            lane="cpu", note="Motor: Content Factory (MIT). Renderizador Remotion tem licença própria."),
        App("removebg", "Remover fundo", "Melhorar", "Recorta o assunto: PNG transparente ou sobre uma cor lisa. Roda na CPU.", "finish", run_removebg,
            lambda t: [dict(id="image", type="files", label="Imagem", accept="image", max=1, min=1),
                       dict(id="background", type="chips", label="Fundo", default="Transparente", options=[opt(k, k) for k in BG_COLORS]),
                       dict(id="crop", type="switch", label="Aparar ao redor do assunto", default=False),
                       dict(id="model", type="chips", label="Modelo", default=bgremove.DEFAULT, options=[opt(k, v["label"], f"{v['size'] / 1e6:.0f} MB") for k, v in bgremove.MODELS.items()], advanced=True),
                       dict(id="cutoff", type="slider", label="Borda dura (0 = suave)", default=0, min=0, max=200, step=5, advanced=True)],
            lane="cpu", note="U²-Net (Apache-2.0), baixado uma vez e conferido por SHA-256. A qualidade em cabelo, vidro e estruturas finas é a do modelo."),
        App("look", "Cor e contraste", "Melhorar", "Looks prontos com intensidade ajustável.", "finish", run_look,
            lambda t: [dict(id="image", type="files", label="Imagem", accept="image", max=1, min=1),
                       dict(id="look", type="chips", label="Look", default=finish.LOOKS[0], options=[opt(v, v) for v in finish.LOOKS]),
                       dict(id="strength", type="slider", label="Intensidade", default=75, min=0, max=100, step=1),
                       dict(id="format", type="chips", label="Formato", default="PNG", options=[opt(v, v) for v in finish.FORMATS], advanced=True)],
            lane="cpu"),
        App("frame", "Enquadrar imagem", "Imagem", "Feed, stories ou paisagem em um toque.", "finish", run_frame,
            lambda t: [dict(id="image", type="files", label="Imagem", accept="image", max=1, min=1),
                       dict(id="ratio", type="chips", label="Proporção", default=next(iter(finish.SIZES)), options=sizes_options(finish.SIZES)),
                       dict(id="fit", type="chips", label="Encaixe", default="Preencher", options=[opt("Preencher", "Preencher"), opt("Manter imagem inteira", "Inteira")]),
                       dict(id="focus", type="hidden", default=[0.5, 0.5]),
                       dict(id="format", type="chips", label="Formato", default="PNG", options=[opt(v, v) for v in finish.FORMATS], advanced=True)],
            lane="cpu"),
        App("chroma", "Trocar fundo (chroma)", "Vídeo", "Substitua o fundo da tomada por uma imagem ou um vídeo.", "finish", run_chroma,
            lambda t: [dict(id="video", type="files", label="Tomada com fundo de cor uniforme", accept="video", max=1, min=1),
                       dict(id="background", type="files", label="Novo cenário (imagem ou vídeo)", accept="image,video", max=1, min=1),
                       dict(id="background_in", type="number", label="Início do cenário (s)", default=0, min=0, step=0.01),
                       dict(id="background_loop", type="switch", label="Repetir cenário em vídeo", default=False,
                            help="Disponível quando o cenário começa em zero."),
                       *[dict(id=f"background_{side}_{axis}", type="slider",
                              label=f"{label} {moment}", default=chroma.BACKGROUND_MOTION[f"{side}_{axis}"],
                              min=1 if axis == "zoom" else 0, max=2 if axis == "zoom" else 1, step=.01,
                              advanced=True)
                         for side, moment in (("start", "no início"), ("end", "no fim"))
                         for axis, label in (("zoom", "Zoom"), ("x", "Posição horizontal"), ("y", "Posição vertical"))],
                       dict(id="background_keyframes", type="hidden", default=[]),
                       dict(id="key_color", type="text", label="Cor do fundo", default="#00ff00",
                            help="Use a cor do fundo em hexadecimal, por exemplo #00b140."),
                       dict(id="similarity", type="slider", label="Similaridade da cor", default=0.20, min=0.01, max=1, step=0.01,
                            help="Ao escolher a cor da tomada, comece com um valor baixo para preservar roupas e pele."),
                       dict(id="blend", type="slider", label="Suavidade das bordas", default=0.10, min=0, max=1, step=0.01),
                       dict(id="despill", type="switch", label="Reduzir reflexo do fundo", default=True, help="Reduz o reflexo quando a cor da tela é verde ou azul."),
                       dict(id="external_matte", type="files", label="Máscara externa (opcional)", accept="video", max=1, min=0, advanced=True,
                            help="Use um vídeo na mesma resolução e com os mesmos tempos de quadro da tomada. Branco preserva o sujeito, preto revela o cenário e cinza suaviza o recorte."),
                       dict(id="preserve_audio", type="switch", label="Manter áudio da tomada", default=True),
                       dict(id="exclusion_boxes", type="boxes", label="Áreas para remover (opcional)", max=16, optional=True, advanced=True,
                            help="Marque equipamentos fora do sujeito, defina quando a caixa deve agir e ajuste a posição ao longo da tomada."),
                       dict(id="matte_preview", type="switch", label="Mostrar máscara", default=False,
                            help="Exibe o recorte do primeiro quadro. Branco mantém a área, preto revela o cenário."),
                       dict(id="matte_video", type="switch", label="Gerar vídeo da máscara", default=False, advanced=True,
                            help="Revise o recorte durante toda a tomada e baixe a máscara em MP4.")], lane="cpu",
            note="O cenário preenche o quadro com corte central. Se você mantiver o som da tomada, o app o converte para AAC."),
        App("clip", "Cortar vídeo", "Vídeo", "Recorte o trecho e ajuste a proporção.", "finish", partial(run_clip, mode=finish.CLIP),
            lambda t: [dict(id="video", type="files", label="Vídeo", accept="video", max=1, min=1),
                       dict(id="start", type="number", label="Início (s)", default=0),
                       dict(id="duration", type="slider", label="Duração (s)", default=5, min=0.5, max=60, step=0.5),
                       dict(id="ratio", type="select", label="Proporção", default="Original", options=[opt("Original", "Original")] + sizes_options(finish.SIZES)),
                       dict(id="fit", type="chips", label="Encaixe", default="Preencher", options=[opt("Preencher", "Preencher"), opt("Manter imagem inteira", "Inteira")], advanced=True),
                       dict(id="mute", type="switch", label="Remover áudio", default=False, advanced=True)],
            lane="cpu"),
        App("still", "Extrair quadro", "Vídeo", "Salve qualquer instante como imagem.", "finish", partial(run_clip, mode=finish.STILL),
            lambda t: [dict(id="video", type="files", label="Vídeo", accept="video", max=1, min=1),
                       dict(id="start", type="number", label="Instante (s)", default=0)], lane="cpu"),
        App("board", "Prancha de cenas", "Vídeo", "Seis momentos do clipe com timecode.", "finish", partial(run_clip, mode=finish.BOARD),
            lambda t: [dict(id="video", type="files", label="Vídeo", accept="video", max=1, min=1),
                       dict(id="start", type="number", label="Início (s)", default=0),
                       dict(id="duration", type="slider", label="Trecho (s)", default=6, min=1, max=60, step=1)], lane="cpu"),
        App("sequence", "Montar sequência", "Vídeo", "Junte de 2 a 8 clipes em um MP4.", "finish", run_sequence,
            lambda t: [dict(id="videos", type="files", label="Clipes (2 a 8)", accept="video", max=8, min=2),
                       dict(id="order", type="text", label="Ordem", default="", help="Ex.: 2, 1, 3. Vazio segue a lista."),
                       dict(id="ratio", type="chips", label="Proporção", default="Paisagem · 16:9", options=sizes_options(finish.SEQUENCE_SIZES)),
                       dict(id="fit", type="chips", label="Encaixe", default="Manter imagem inteira", options=[opt("Preencher", "Preencher"), opt("Manter imagem inteira", "Inteira")], advanced=True),
                       dict(id="mute", type="switch", label="Sem áudio", default=False, advanced=True)], lane="cpu"),
        App("compare", "Comparar imagens", "Melhorar", "Antes e depois lado a lado.", "finish", run_compare,
            lambda t: [dict(id="before", type="files", label="Antes", accept="image", max=1, min=1),
                       dict(id="after", type="files", label="Depois", accept="image", max=1, min=1)], lane="cpu"),
        App("matte-edit", "Retocar máscara", "Vídeo", "Pinte sobre a tomada e escolha em quais quadros aplicar cada traço.", "finish", run_matte_edit,
            lambda t: [dict(id="video", type="files", label="Tomada original", accept="video", max=1, min=1),
                       dict(id="mask", type="files", label="Máscara animada", accept="video", max=1, min=1),
                       dict(id="strokes", type="hidden", default=[])],
            lane="cpu", note="Use o pincel para incluir ou excluir áreas. A nova máscara é salva separadamente."),
        App("sam2", "Selecionar objeto", "Vídeo", "Desenhe uma caixa e acompanhe o objeto com uma máscara animada.", "finish", run_sam2,
            lambda t: [dict(id="video", type="files", label="Tomada original", accept="video", max=1, min=1),
                       dict(id="boxes", type="boxes", label="Objeto no primeiro quadro", max=1, default=[])],
            note="SAM 2.1 Tiny · MP4 de 2 a 81 quadros com taxa constante. Branco marca o objeto. Revise o recorte antes de editar."),
        App("recolor", "Ajustar cor do objeto", "Vídeo", "Mude a matiz na região branca da máscara sem gerar novos quadros.", "finish", run_recolor,
            lambda t: [dict(id="video", type="files", label="Tomada original", accept="video", max=1, min=1),
                       dict(id="mask", type="files", label="Máscara animada", accept="video", max=1, min=1),
                       dict(id="degrees", type="slider", label="Matiz (graus)", min=-180, max=180, step=1, default=-120,
                            help="Gire o tom de todas as cores selecionadas. Comece em −120° para passar de vermelho a azul."),
                       dict(id="saturation", type="slider", label="Saturação", min=0, max=3, step=.05, default=1)],
            lane="cpu", note="Ajuste local em CPU · Use uma máscara do SAM ou um MP4 sincronizado. O áudio é mantido."),
        App("vace", "Editar objeto", "Vídeo", "Altere a região branca de uma máscara e conserve o restante da tomada.", "finish", run_vace,
            lambda t: [dict(id="video", type="files", label="Tomada original", accept="video", max=1, min=1),
                       dict(id="mask", type="files", label="Máscara animada", accept="video", max=1, min=1,
                            help="Branco edita, preto preserva. Use Selecionar objeto para criar esta máscara."),
                       dict(id="reference", type="files", label="Referência visual (opcional)", accept="image", max=1, min=0,
                            help="Use @nome na descrição para trazer a foto e o texto do Elenco. Uma imagem enviada aqui substitui a foto e mantém o texto."),
                       dict(id="prompt", type="textarea", label="Como a cena deve ficar", required=True, rows=3, default=""),
                       dict(id="negative", type="textarea", label="O que evitar", default="", advanced=True),
                       dict(id="steps", type="slider", label="Passos", min=1, max=50, step=1, default=20, advanced=True),
                       dict(id="cfg", type="slider", label="CFG", min=1, max=10, step=.5, default=5, advanced=True),
                       dict(id="seed", type="number", label="Seed", default=-1, advanced=True)],
            note="Wan 2.1 VACE 1.3B · Experimental. MP4 de 2 a 81 quadros, com máscara de mesmo tamanho e ritmo. Mantém o áudio original."),
        App("openjutsu", "Trocar personagem", "Identidade", "Aplique uma referência a um clipe (OpenJutsu H3).", "identity", run_openjutsu,
            lambda t: [dict(id="video", type="files", label="Clipe de atuação", accept="video", max=1, min=1),
                       dict(id="character", type="files", label="Personagem", accept="image", max=1, min=1),
                       dict(id="anchor", type="files", label="Primeiro quadro pronto (opcional)", accept="image", max=1, min=0, advanced=True),
                       dict(id="start", type="number", label="Início (s)", default=0),
                       dict(id="seconds", type="slider", label="Duração (s)", default=5, min=5, max=15, step=0.5),
                       dict(id="quality", type="chips", label="Resolução", default=480, options=[opt(480, "480"), opt(768, "768")]),
                       dict(id="direction", type="textarea", label="Direção adicional", default="", rows=2, advanced=True),
                       dict(id="seed", type="number", label="Seed", default=-1, advanced=True)],
            min_vram=openjutsu.MIN_GPU_BYTES // (1024**3),
            note="O worker exige uma GPU da classe de 96 GB e seleciona a maior pessoa no quadro inicial. Use um clipe com um único sujeito em destaque."),
        App("workflow", "Workflow ComfyUI", "Avançado", "Execute um grafo em API JSON.", "workflow", run_workflow,
            lambda t: [dict(id="graph", type="files", label="Workflow API JSON", accept=".json", max=1, min=1),
                       dict(id="media", type="files", label="Mídias de entrada", accept="image,video,audio", max=8, min=0)]),
        App("benchmark", "Benchmark da placa", "Sistema", "Frio, quente e VRAM medidos com seeds novas.", "workflow", run_benchmark,
            lambda t: [], hidden=True),
    ]


def lab_prompt():
    return ("Crie um retrato usando a pessoa da primeira imagem como referência de identidade. "
            "Use a segunda imagem como referência de pose, enquadramento, luz e cenário. "
            "Preserve os traços do rosto da primeira pessoa.")


REGISTRY = None


def registry():
    global REGISTRY
    if REGISTRY is None:
        REGISTRY = {app.id: app for app in build_registry()}
    return REGISTRY
