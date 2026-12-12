"""Short hardware and CUDA check. Runs on the Colab VM."""
import json
import shutil
import sys
import torch

gpu = torch.cuda.get_device_properties(0)
if sys.argv[1] not in gpu.name.split():
    raise RuntimeError(f"GPU inesperada: {gpu.name}")
a = torch.ones((256, 256), device="cuda")
assert (a @ a).mean().item() == 256
print("CLONFIELD_PROBE", json.dumps(dict(gpu=gpu.name, vram_gib=round(gpu.total_memory / 2**30, 1),
                      cuda=torch.version.cuda, torch=torch.__version__,
                      free_gib=shutil.disk_usage("/content").free // 2**30,
                      ffmpeg=bool(shutil.which("ffmpeg")), ffprobe=bool(shutil.which("ffprobe")))))
