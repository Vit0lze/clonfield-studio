"""Single-object SAM 2.1 Tiny tracking for prepared CFR clips of up to 81 frames."""

import json
from fractions import Fraction
from pathlib import Path
import subprocess
import tempfile

import numpy as np

MODEL = "facebook/sam2.1-hiera-tiny"
REVISION = "de431c4043854a71d8101e17995dfe596bf101a5"


def _tracker(box, height, width, check):
    try:
        import torch
        from transformers import Sam2VideoModel, Sam2VideoProcessor
    except (ImportError, RuntimeError) as exc:
        raise RuntimeError("Instale o SAM 2.1 com pip install -r requirements-sam2.txt e reinicie o Studio.") from exc

    device = "cuda" if torch.cuda.is_available() else "cpu"
    processor = Sam2VideoProcessor.from_pretrained(MODEL, revision=REVISION)
    check()
    model = Sam2VideoModel.from_pretrained(MODEL, revision=REVISION, use_safetensors=True).to(device).eval()
    session = processor.init_video_session(inference_device=device, video_storage_device="cpu")
    x, y, w, h = box
    corners = [x * width, y * height, min(x + w, 1) * width, min(y + h, 1) * height]
    processor.add_inputs_to_inference_session(
        inference_session=session, frame_idx=0, obj_ids=1,
        input_boxes=[[corners]], original_size=(height, width),
    )

    @torch.inference_mode()
    def predict(frame):
        inputs = processor(images=frame, return_tensors="pt")
        result = model(inference_session=session, frame=inputs.pixel_values[0])
        masks = processor.post_process_masks([result.pred_masks], original_sizes=[[height, width]], binarize=True)
        return masks[0][0, 0].cpu().numpy()

    return predict


def segment(video, output, box, fps, progress, check):
    """Write a silent H.264 matte atomically. Box is normalized left, top, width, height."""
    check()
    x, y, w, h = map(float, box)
    if not (0 <= x < 1 and 0 <= y < 1 and 0 < w <= 1 and 0 < h <= 1
            and x + w <= 1.000001 and y + h <= 1.000001):
        raise ValueError("A caixa precisa ficar dentro do primeiro quadro.")
    rate = Fraction(str(fps)).limit_denominator(100000)
    if rate <= 0:
        raise ValueError("A taxa de quadros precisa ser positiva.")
    metadata = subprocess.check_output([
        "ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
        "stream=width,height,nb_frames", "-of", "json", str(video),
    ])
    streams = json.loads(metadata)["streams"]
    if not streams:
        raise ValueError("O arquivo não tem vídeo.")
    stream = streams[0]
    width, height = stream["width"], stream["height"]
    count = int(stream["nb_frames"])
    if not (1 <= count <= 81) or width % 2 or height % 2:
        raise ValueError("Prepare um vídeo de 1 a 81 quadros com dimensões pares.")
    progress(0, desc="Carregando SAM 2.1 Tiny")
    predict = _tracker((x, y, w, h), height, width, check)
    check()
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg = ["ffmpeg", "-nostdin", "-v", "error", "-xerror"]
    decode = ffmpeg + ["-noautorotate", "-i", str(video), "-map", "0:v:0", "-vsync", "0",
                       "-pix_fmt", "rgb24", "-f", "rawvideo", "pipe:1"]
    with tempfile.TemporaryDirectory(dir=output.parent) as folder:
        temp = Path(folder) / "mask.mp4"
        encode = ffmpeg + ["-f", "rawvideo", "-pix_fmt", "gray", "-s", f"{width}x{height}",
                           "-framerate", str(rate), "-i", "pipe:0", "-c:v", "libx264", "-crf", "8",
                           "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(temp)]
        with subprocess.Popen(decode, stdout=subprocess.PIPE) as src, subprocess.Popen(encode, stdin=subprocess.PIPE) as dst:
            try:
                for index in range(count):
                    check()
                    raw = src.stdout.read(width * height * 3)
                    if len(raw) != width * height * 3:
                        raise ValueError("O vídeo terminou antes do quadro esperado.")
                    frame = np.frombuffer(raw, np.uint8).reshape(height, width, 3).copy()
                    mask = predict(frame)
                    check()
                    if mask.shape != (height, width) or (index == 0 and not mask.any()):
                        raise ValueError("O SAM 2.1 não encontrou o objeto. Ajuste a caixa no primeiro quadro.")
                    dst.stdin.write((mask.astype(np.uint8) * 255).tobytes())
                    progress((index + 1) / (count + 1), desc=f"SAM 2.1 · quadro {index + 1}/{count}")
                if src.stdout.read(1) or src.wait():
                    raise ValueError("Não foi possível confirmar o número de quadros.")
                dst.stdin.close()
                if dst.wait():
                    raise RuntimeError("Falha ao gravar o vídeo da máscara.")
            finally:
                for proc in (src, dst):
                    if proc.poll() is None:
                        proc.kill()
        check()
        temp.replace(output)
    progress(1, desc="Máscara pronta")
    return output


def run_isolated(video, output, box, fps, progress, check):
    """Release the model and CUDA context before the next ComfyUI job."""
    import os
    import sys
    import time

    local = Path(__file__).resolve().parent / "outputs" / "sam2-env" / "bin" / "python"
    python = os.environ.get("CLONFIELD_SAM_PYTHON") or (str(local) if local.is_file() else sys.executable)
    with tempfile.TemporaryDirectory(dir=Path(output).parent) as folder:
        events = Path(folder) / "progress"
        events.touch()
        with events.open("rb") as reader, events.open("ab") as writer:
            child = subprocess.Popen([python, str(Path(__file__).resolve()), str(video), str(output),
                                      json.dumps(box), str(fps)], stdout=writer,
                                     env={"OMP_NUM_THREADS": "4", **os.environ, "USE_TF": "0", "USE_FLAX": "0"})
            try:
                deadline = time.monotonic() + 1200
                while child.poll() is None:
                    check()
                    if time.monotonic() > deadline:
                        raise RuntimeError("SAM 2.1 ultrapassou 20 minutos. Encurte a tomada.")
                    for line in reader:
                        if line.startswith(b"sam:"):
                            progress(*json.loads(line[4:]))
                    time.sleep(.25)
                if child.returncode:
                    raise RuntimeError("Falha no SAM 2.1. Confira o ambiente requirements-sam2.txt, os pesos e o log do Studio.")
            finally:
                if child.poll() is None:
                    child.terminate()
                    try:
                        child.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        child.kill()
                        child.wait()
    return Path(output)


if __name__ == "__main__":
    import sys

    def report(fraction, desc):
        print("sam:" + json.dumps([fraction, desc]), flush=True)

    segment(sys.argv[1], sys.argv[2], json.loads(sys.argv[3]), sys.argv[4], report, lambda: None)
