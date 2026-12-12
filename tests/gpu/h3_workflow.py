"""Export an offline MiniMax H3 API graph for an authorized ComfyUI worker.

Uses the Comfy-Org MiniMax-H3 filenames. Does not fetch weights or submit jobs.
"""
import argparse
import json
from pathlib import Path

DENOISERS = {
    "w6a8": "minimax_h3_fl2va_pruned_w6a8.safetensors",
    "int8": "minimax_h3_fl2va_pruned_int8_convrot.safetensors",
}


def build(prompt, *, first_frame=None, seconds=5, seed=4351, quant="w6a8", turbo=True):
    """Follow the official H3 FL2VA template, resolving switch nodes before export."""
    if not prompt.strip() or type(seconds) is not int or not 5 <= seconds <= 15:
        raise ValueError("Informe uma descrição e uma duração inteira de 5 a 15 segundos.")
    if type(seed) is not int or not 0 <= seed < 2**53 or quant not in DENOISERS:
        raise ValueError("Confira a seed e a quantização.")
    if first_frame is not None and (not first_frame or Path(first_frame).name != first_frame
                                    or first_frame in {".", ".."} or "\\" in first_frame):
        raise ValueError("Indique o nome de uma foto no diretório input do ComfyUI.")
    length = seconds * 24
    length += (5 - length) % 17
    graph = {}

    def add(key, kind, **inputs):
        graph[key] = {"class_type": kind, "inputs": inputs}
        return [key, 0]

    model = add("1", "UNETLoader", unet_name=DENOISERS[quant], weight_dtype="default")
    if turbo:
        model = add("2", "LoraLoaderModelOnly", model=model, strength_model=1.0,
                    lora_name="minimax_h3_fl2v_turbo_8step_v1.0_comfyui_bf16.safetensors")
    clip = add("3", "CLIPLoader", type="minimax", device="default",
               clip_name="qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors")
    video_vae = add("4", "VAELoader", vae_name="minimax_h3_video_vae_int8_convrot.safetensors")
    audio_vae = add("5", "VAELoader", vae_name="minimax_h3_audio_vae_fp32.safetensors")
    image = {"first_frame": add("6", "LoadImage", image=first_frame)} if first_frame else {}
    condition = add("7", "MiniMaxH3ImageToVideo", prompt=prompt, clip=clip, vae=video_vae,
                    width=864, height=480, length=length, **image)
    guider = add("8", "BasicGuider", model=model, conditioning=condition)
    noise = add("9", "RandomNoise", noise_seed=seed)
    sampler = add("10", "KSamplerSelect", sampler_name="res_multistep")
    sigmas = add("11", "BasicScheduler", model=model, scheduler="simple", steps=8 if turbo else 20, denoise=1.0)
    av = add("12", "SamplerCustomAdvanced", noise=noise, guider=guider, sampler=sampler,
             sigmas=sigmas, latent_image=["7", 1])
    images = add("13", "VAEDecode", samples=av, vae=video_vae)
    audio = add("14", "VAEDecodeAudio", samples=av, vae=audio_vae)
    video = add("15", "CreateVideo", fps=24, images=images, audio=audio)
    add("16", "SaveVideo", filename_prefix="ClonField/H3", format="auto", codec="auto", video=video)
    return graph


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--prompt", required=True)
    parser.add_argument("--first-frame")
    parser.add_argument("--seconds", type=int, default=5)
    parser.add_argument("--seed", type=int, default=4351)
    parser.add_argument("--quant", choices=DENOISERS, default="w6a8")
    parser.add_argument("--full", dest="turbo", action="store_false")
    args = vars(parser.parse_args())
    output = args.pop("output")
    workflow = build(**args)
    with output.open("x", encoding="utf8") as stream:
        json.dump(workflow, stream, ensure_ascii=False, indent=2)
