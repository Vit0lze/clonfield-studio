"""Capability router: which Studio app should handle this request next?

Contract adapted from BillionsBobby/JevRouter (MIT, b1cdf80): a decision provider returns a probability distribution
over typed candidates; the router owns availability, permissions and confirmation around it. Filtered candidates are
never re-normalised: the provider's probabilities stay untouched and availability lives under `router`.
Decision-only: nothing is executed here.

Provider: local_provider (keyword + media-kind evidence, offline, nothing leaves the machine). The chat's decisions are made by the
local agent (cf_agent); this module only ranks apps for the Home suggestion and as the chat's fallback when no model answers.
"""

import math
import re
import unicodedata

# app id -> (media kinds the app needs among the user's attachments, evidence keywords, risk)
CAPABILITIES = {
    "create": (set(), "criar gerar imagem foto desenho ilustracao arte create generate image picture draw render", "low"),
    "compare_models": (set(), "comparar modelos comparacao benchmark lado a lado velocidade compare models side", "low"),
    "character_sheet": ({"image"}, "folha de personagem turnaround angulos expressoes personagem character sheet model sheet views", "low"),
    "coverage": ({"image"}, "cobertura de cena planos nove angulos camera plano geral close coverage shots", "low"),
    "flf2v": ({"image"}, "entre dois quadros transicao loop sem emenda quadro final primeiro ultimo first last frame transition seamless loop", "low"),
    "storyboard": (set(), "storyboard roteiro historia planos quadrinhos animatic sequencia cenas story shots", "low"),
    "chroma": ({"video"}, "chroma chromakey cromakey chroma-key fundo verde azul tela green screen blue screen composição chroma", "low"),
    "removebg": ({"image"}, "remover fundo recortar recorte transparente png sem fundo tirar fundo remove background cutout transparent", "low"),
    "edit": ({"image"}, "editar mudar trocar alterar tirar remover adicionar edit change replace remove add modify", "low"),
    "relight": ({"image"}, "luz iluminacao iluminar sombra relight lighting light shadow", "low"),
    "portrait": ({"image"}, "rosto identidade pessoa retrato pose face identity portrait person same", "low"),
    "region": ({"image"}, "mascara pintar regiao area retocar apenas somente so mask inpaint region retouch only", "low"),
    "animate": ({"image"}, "animar movimento mover camera video animate motion move", "low"),
    "text2video": (set(), "video clipe cena filmar text2video clip film movie", "low"),
    "upscale": ({"image"}, "ampliar amplie ampliado aumentar resolucao upscale enlarge bigger resolution", "low"),
    "seedvr2": ({"image"}, "restaurar nitidez detalhe melhorar qualidade restore sharpen enhance detail", "low"),
    "seethrough": ({"image"}, "camadas psd anime layers transparencia separar partes rigging live2d decompose", "low"),
    "look": ({"image"}, "cor contraste filtro look grade tom color contrast filter tone", "low"),
    "frame": ({"image"}, "enquadrar proporcao recortar story reels feed frame crop ratio aspect", "low"),
    "clip": ({"video"}, "cortar trecho recortar clip cut trim", "low"),
    "still": ({"video"}, "extrair quadro frame captura still screenshot", "low"),
    "board": ({"video"}, "prancha storyboard momentos cenas board contact sheet", "low"),
    "sequence": ({"video"}, "juntar unir concatenar sequencia montar join merge concatenate sequence", "low"),
    "outpaint": ({"image"}, "expandir estender aumentar o fundo bordas lados cena outpaint expand extend canvas wider", "low"),
    "restore": ({"image"}, "restaurar foto antiga riscos poeira desfoque ruido recuperar restore old scratches dust denoise", "low"),
    "outfit": ({"image"}, "roupa vestir trocar roupa figurino outfit dress clothes swap wear", "low"),
    "faceswap": ({"image"}, "trocar rosto cara face swap deepfake colocar rosto substituir rosto", "medium"),
    "audio": (set(), "audio som efeito sonoro musica trilha ambiente loop sfx barulho sound music track ambience", "low"),
    "image3d": ({"image"}, "3d modelo malha glb objeto tridimensional mesh trellis pixal3d model", "low"),
    "moss": (set(), "caixas layout posicionar letreiro texto na imagem bbox boxes layout cartaz poster redesenhar area", "low"),
    "scail2": ({"video", "image"}, "substituir personagem trocar personagem no video scail pose replace character swap actor", "medium"),
    "animate2": ({"video", "image"}, "animar personagem seguir movimento dancar imitar movimento animate character motion transfer dance", "low"),
    "bfs": ({"image"}, "trocar cabeca corpo inteiro cabeca bfs head swap body swap substituir cabeca", "medium"),
    "compare": ({"image"}, "comparar antes depois lado compare before after side", "low"),
    "openjutsu": ({"video", "image"}, "trocar personagem swap substituir pessoa no video replace character", "high"),
}


def tokens(text):
    text = unicodedata.normalize("NFKD", text.lower()).encode("ascii", "ignore").decode()
    return set(re.findall(r"[a-z0-9]+", text))


def missing_media(app_id, needs, media):
    if app_id == "seedvr2" and "video" in media:
        return set()
    return needs - media


def local_provider(request, media):
    """Probabilities over every capability. Media kinds are hard evidence, keywords soft evidence."""
    words = tokens(request)
    scores = {}
    for app_id, (needs, keywords, _risk) in CAPABILITIES.items():
        hits = len(words & tokens(keywords))
        score = 1.2 * hits
        if needs and not missing_media(app_id, needs, media):
            score += 0.8
        elif needs:
            score -= 3.0  # cannot run without that media
        elif not needs and not media and app_id == "create":
            score += 0.5
        scores[app_id] = score
    top = max(scores.values())
    exp = {k: math.exp(v - top) for k, v in scores.items()}
    total = sum(exp.values())
    return {k: v / total for k, v in exp.items()}


def route(request, media, registry, tier, installed_nodes=None, provider=None):
    """Return ranked candidates. `media` is a set of kinds: image, video, audio."""
    request = (request or "").strip()
    if not request and not media:
        raise ValueError("Descreva o que quer fazer ou anexe uma mídia.")
    media = set(media or ())
    probs = (provider or local_provider)(request, media)
    used = "local" if provider is None else getattr(provider, "__name__", "custom")
    ranked = []
    for app_id, p in sorted(probs.items(), key=lambda kv: -kv[1]):
        app = registry.get(app_id)
        if app is None:
            continue
        reasons = []
        if app.blocked_for(tier):
            reasons.append(f"precisa de ~{app.min_vram} GB de VRAM; a placa tem {tier.vram_gb:.0f} GB")
        needs = CAPABILITIES[app_id][0]
        missing = missing_media(app_id, needs, media)
        if missing:
            reasons.append("faltam mídias: " + ("imagem ou vídeo" if app_id == "seedvr2" else ", ".join(sorted(missing))))
        risk = CAPABILITIES[app_id][2]
        ranked.append(dict(app=app_id, title=app.title, probability=round(p, 4),
                           router=dict(available=not reasons, reasons=reasons, risk=risk,
                                       confirm=risk in ("medium", "high"))))
    available = [c for c in ranked if c["router"]["available"]]
    return dict(request=request, media=sorted(media), provider=used, fallback=None, candidates=ranked,
                choice=available[0]["app"] if available else None)


# What each app hands to the next step (media kinds), used to chain a plan.
PRODUCES = {"bfs": "image", "scail2": "video", "animate2": "video", "moss": "image", "image3d": "file", "audio": "audio", "chroma": "video", "faceswap": "image", "outpaint": "image", "restore": "image", "outfit": "image", "clip": "video", "sequence": "video", "text2video": "video", "animate": "video", "openjutsu": "video",
            "board": "image", "compare": "image", "seethrough": "image"}


def has_evidence(request, media):
    """True when the text names something an app does, or media is attached. Plain talk ("oi, tudo bem?") has none."""
    if media:
        return True
    words = tokens(request)
    return any(words & tokens(keywords) for _needs, keywords, _risk in CAPABILITIES.values())


QUALITY = {"alta", "maxima", "maximo", "melhor", "altissima", "ultra", "4k", "8k"}


def chain_apps(request, media):
    """Ordered app ids when the text asks for several stages in one go (make an image, enlarge it, then animate it). Canonical order,
    not word order: cutting the background comes before the look, the look before enlarging, enlarging before the video. [] if fewer than two."""
    words = tokens(request)
    has_image, has_video = "image" in media, "video" in media
    stages = []
    wants_video = bool(words & {"video", "animar", "anime", "animacao", "clipe", "filme", "movimento"}) and not has_video
    enlarge = bool(words & {"upscale", "ampliar", "amplie", "ampliado", "resolucao", "nitidez", "4k", "8k"}) or ("qualidade" in words and bool(words & QUALITY))
    if not has_image and wants_video and words & {"gere", "gerar", "crie", "criar", "imagem", "foto", "ilustracao", "desenhe"}:
        stages.append("create")
    elif not has_image and not has_video and enlarge and words & {"gere", "gerar", "crie", "criar", "imagem", "foto", "ilustracao", "desenhe"}:
        stages.append("create")
    if "fundo" in words and words & {"remover", "tirar", "sem", "recortar", "remova", "tire"}:
        stages.append("removebg")
    if words & {"look", "filtro"}:
        stages.append("look")
    if enlarge:
        stages.append("upscale")
    if wants_video:
        stages.append("flf2v" if "loop" in words else ("animate" if (has_image or "create" in stages or stages) else "text2video"))
    return stages if len(stages) >= 2 else []


def plan(request, media, registry, tier):
    """One suggested step from the local ranking (the local agent plans longer chains in the chat). Decision-only."""
    request = (request or "").strip()
    media = set(media or ())
    if not request:
        raise ValueError("Descreva o que quer fazer.")
    if not has_evidence(request, media):
        return dict(request=request, media=sorted(media), provider="local", steps=[], complete=False, conversation=True)
    chain = [a for a in chain_apps(request, media) if registry.get(a) is not None]
    if len(chain) >= 2:
        steps = [dict(app=a, title=registry[a].title, probability=1.0, chain=True) for a in chain]
        return dict(request=request, media=sorted(media), provider="local", steps=steps, complete=True, conversation=False, chain=True)
    best = next((c for c in route(request, media, registry, tier)["candidates"] if c["router"]["available"]), None)
    steps = [dict(app=best["app"], title=best["title"], probability=best["probability"])] if best else []
    return dict(request=request, media=sorted(media), provider="local", steps=steps, complete=bool(steps), conversation=False)
