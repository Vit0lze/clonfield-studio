"""Isolated Diffusers run for the same 33-frame driver scene, with a local LTX snapshot."""
import argparse
import gc
import hashlib
import shutil
import subprocess
import threading
import time
from pathlib import Path

import driver_take as scene
from video_matrix import SEED, sample_gpu, save

REPO = "Lightricks/LTX-Video-0.9.5"
REVISION = "e58e28c39631af4d1468ee57a853764e11c1d37e"


def download(folder):
    from huggingface_hub import snapshot_download
    snapshot_download(REPO, revision=REVISION, local_dir=folder, max_workers=2,
                      allow_patterns=["model_index.json", "scheduler/*", "text_encoder/*",
                                      "tokenizer/*", "transformer/*", "vae/*"])


def encode(folder):
    import torch
    import sentencepiece as sp
    from transformers import T5EncoderModel

    # Both benchmark prompts are plain text, without T5 sentinel tokens.
    # Use the native SentencePiece model directly to avoid protobuf conversion.
    tokenizer = sp.SentencePieceProcessor(model_file=str(folder / "tokenizer" / "spiece.model"))
    if (tokenizer.pad_id(), tokenizer.eos_id()) != (0, 1):
        raise ValueError("Vocabulário T5 incompatível com o ensaio.")
    tokens = torch.zeros((2, 128), dtype=torch.long, device="cuda")
    for index, prompt in enumerate((scene.ACTION, scene.NEGATIVE)):
        ids = tokenizer.encode(prompt)[:127] + [tokenizer.eos_id()]
        tokens[index, :len(ids)] = torch.tensor(ids, device="cuda")
    # Load directly to the GPU, then release T5 before loading the denoiser.
    model = T5EncoderModel.from_pretrained(folder / "text_encoder", local_files_only=True,
                                           torch_dtype=torch.float16, device_map={"": "cuda:0"}).eval()
    with torch.inference_mode():
        em = model(tokens)[0]
        if not torch.isfinite(em).all():
            raise ValueError("O T5 produziu valores não finitos.")
    mask = tokens.ne(tokenizer.pad_id())
    return dict(prompt_embeds=em[:1], negative_prompt_embeds=em[1:],
                prompt_attention_mask=mask[:1], negative_prompt_attention_mask=mask[1:])


def generate(folder, image, dest, steps):
    import torch
    import diffusers
    import numpy as np
    from PIL import Image

    print("T5", flush=True)
    embeddings = encode(folder)
    gc.collect()
    torch.cuda.empty_cache()
    print("LTX", flush=True)
    pipe = diffusers.LTXImageToVideoPipeline.from_pretrained(
        folder, text_encoder=None, tokenizer=None, torch_dtype=torch.float16, local_files_only=True
    ).to("cuda")
    pipe.vae.enable_tiling()
    with Image.open(image) as source, torch.inference_mode():
        frames = pipe(image=source.convert("RGB"), **embeddings, width=832, height=480,
                      num_frames=33, frame_rate=16, num_inference_steps=steps, guidance_scale=3.,
                      generator=torch.Generator("cuda").manual_seed(SEED), output_type="np").frames[0]
    if frames.shape != (33, 480, 832, 3) or not np.isfinite(frames).all():
        raise ValueError("A saída do LTX não tem as dimensões ou os valores esperados.")
    subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-f", "rawvideo", "-s", "832x480",
                    "-pix_fmt", "rgb24", "-r", "16", "-i", "-", "-c:v", "libx264", "-crf", "15",
                    "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(dest / "wan.mp4")],
                   check=True, input=(frames.clip(0, 1)*255).round().astype(np.uint8).tobytes(), timeout=120)
    return diffusers.__version__, type(pipe.scheduler).__name__


def execute(folder, image, output, steps):
    dest = output / f"diffusers-ltx-{steps}"
    dest.mkdir(exist_ok=True, parents=True)
    if (dest / "wan.mp4").exists():
        raise FileExistsError(dest / "wan.mp4")
    shutil.copyfile(image, dest / "flux.png")
    info = dict(model="ltxv-2b", engine="Diffusers", steps=steps, cfg=3, seed=SEED,
                prompt=scene.ACTION, negative=scene.NEGATIVE, dtype="fp16",
                image_sha256=hashlib.sha256(image.read_bytes()).hexdigest())
    samples, stop = [], threading.Event()
    monitor = threading.Thread(target=sample_gpu, args=(stop, samples), daemon=True)
    monitor.start()
    start = time.monotonic()
    try:
        version, sampler = generate(folder, image, dest, steps)
        info.update(status="ok", sampler=sampler, version=version,
                    video_sha256=hashlib.sha256((dest / "wan.mp4").read_bytes()).hexdigest())
    except Exception as exc:
        info.update(status="failed", error=str(exc).split("http")[0][-450:])
        raise
    finally:
        stop.set()
        monitor.join(timeout=8)
        info.update(seconds=round(time.monotonic()-start, 2), peak_mib=max(samples, default=None))
        save(dest / "run.json", info)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("weights", type=Path)
    parser.add_argument("image", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--steps", type=int, choices=(20, 30), default=30)
    parser.add_argument("--download", action="store_true")
    opts = parser.parse_args()
    if opts.download:
        download(opts.weights)
    execute(opts.weights, opts.image, opts.output, opts.steps)
