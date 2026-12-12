"""Wan 2.1 VACE 1.3B inpainting on native ComfyUI v0.44.0 nodes.

Both MP4s are already aligned. Return the raw generated clip for external
compositing and audio restoration. See docs/SELECAO_E_EDICAO_DE_OBJETOS.md for the T4 trial.
"""
import os
import secrets
from pathlib import Path

import cf_download
from cf_seedvr2 import upload_input
from cf_wan import TEXT_ENCODER, VAE_21, integer_control
from cf_workflows import require_nodes

VACE = ("diffusion_models", "Comfy-Org/Wan-2.1", "split_files/diffusion_models/wan2.1_vace_1.3B_fp16.safetensors",
        "d6258323e18f14c60d37899da97ca555f3118259", 4_309_519_800, "640ccc0577e6a5d4bb15cd91b11b699ef914fc55f126c5a1c544e152130784f2")
WEIGHTS = (VACE, TEXT_ENCODER, VAE_21)


def make_graph(prompt, negative, width, height, frames, fps, steps, cfg, seed, *, reference=False):
    width = integer_control(width, "Largura", 16, 16384)
    height = integer_control(height, "Altura", 16, 16384)
    frames = integer_control(frames, "Quadros", 1, 16384)
    steps = integer_control(steps, "Passos", 1, 10000)
    seed = integer_control(seed, "Seed", -1, 2**53 - 1)
    if width % 16 or height % 16 or frames % 4 != 1:
        raise ValueError("O VACE exige dimensões múltiplas de 16 e 4n+1 quadros.")
    if not 1 <= float(fps) <= 120 or not 0 <= float(cfg) <= 100:
        raise ValueError("Use de 1 a 120 FPS e CFG de 0 a 100.")

    def node(kind, **inputs):
        return {"class_type": kind, "inputs": inputs}

    graph = {
        "1": node("LoadVideo", file="video.mp4"),
        "2": node("LoadVideo", file="mask.mp4"),
        "3": node("GetVideoComponents", video=["1", 0]),
        "4": node("GetVideoComponents", video=["2", 0]),
        "5": node("ImageToMask", image=["4", 0], channel="red"),
        "6": node("ThresholdMask", mask=["5", 0], value=0.5),
        # WanVaceToVideo encodes the masked pixels as reactive guidance.
        # Fill them with neutral gray so the removed object cannot guide the edit.
        "7": node("SolidMask", width=width, height=height, value=0.5),
        "8": node("MaskToImage", mask=["7", 0]),
        "9": node("ImageCompositeMasked", destination=["3", 0], source=["8", 0], mask=["6", 0], x=0, y=0, resize_source=False),
        "10": node("UNETLoader", unet_name=Path(VACE[2]).name, weight_dtype="default"),
        "11": node("ModelSamplingSD3", model=["10", 0], shift=8.0),
        "12": node("CLIPLoader", clip_name=Path(TEXT_ENCODER[2]).name, type="wan", device="default"),
        "13": node("VAELoader", vae_name=Path(VAE_21[2]).name),
        "14": node("CLIPTextEncode", clip=["12", 0], text=prompt.strip()),
        "15": node("CLIPTextEncode", clip=["12", 0], text=(negative or "").strip()),
        "16": node("WanVaceToVideo", positive=["14", 0], negative=["15", 0], vae=["13", 0],
                   width=width, height=height, length=frames, batch_size=1, strength=1.0,
                   control_video=["9", 0], control_masks=["6", 0]),
        "17": node("KSampler", model=["11", 0], positive=["16", 0], negative=["16", 1], latent_image=["16", 2],
                   seed=secrets.randbelow(2**32) if seed == -1 else seed, steps=steps, cfg=float(cfg),
                   sampler_name="uni_pc", scheduler="simple", denoise=1.0),
        "18": node("VAEDecode", vae=["13", 0], samples=["17", 0]),
        "19": node("CreateVideo", images=["18", 0], fps=float(fps)),
        "20": node("SaveVideo", video=["19", 0], filename_prefix="ClonField/VACE", format="mp4", **{"format.codec": "h264"}),
    }
    if reference:
        graph["21"] = node("LoadImage", image="reference.png")
        graph["16"]["inputs"]["reference_image"] = ["21", 0]
        # WanVaceToVideo prepends reference latents and reports their count on output 3.
        graph["22"] = node("TrimVideoLatent", samples=["17", 0], trim_amount=["16", 3])
        graph["18"]["inputs"]["samples"] = ["22", 0]
    return graph


def prepare(session, graph, progress, *, video, mask, reference=None):
    """Verify pinned weights before uploading aligned MP4s and an optional reference PNG."""
    if ("21" in graph) != (reference is not None):
        raise ValueError("A imagem de referência deve corresponder à configuração do fluxo VACE.")
    require_nodes(session, graph)
    root = Path(os.environ.get("CLONFIELD_COMFY_MODELS", "/content/ComfyUI/models"))
    for index, (folder, repo, filename, revision, size, sha) in enumerate(WEIGHTS):
        target = root / folder / Path(filename).name
        if not (target.exists() or target.is_symlink()):
            try:
                cf_download.fetch_hf(repo, filename, target, revision=revision, token=os.environ.get("HF_TOKEN") or None,
                                     progress=progress)
            except cf_download.DownloadError as exc:
                raise ValueError(str(exc)) from None
        if progress:
            progress(0.1, desc=f"Verificando {target.name} ({index + 1}/{len(WEIGHTS)})")
        cf_download.verify_weight(target, size, sha)
    if progress:
        inputs = "vídeo, máscara e referência" if reference is not None else "vídeo e máscara"
        progress(0.12, desc=f"Enviando {inputs} ao ComfyUI")
    graph["1"]["inputs"]["file"] = upload_input(session, video)
    graph["2"]["inputs"]["file"] = upload_input(session, mask)
    if reference is not None:
        graph["21"]["inputs"]["image"] = upload_input(session, reference)
