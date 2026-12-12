# Vendored: jutsuhq/content-factory

- Source: https://github.com/jutsuhq/content-factory  commit 0ea76329ce23201d11fcfcebc9b236a9e3f58b93  (MIT, © 2026 Content Factory contributors; LICENSE alongside)
- Copied unmodified: engine/src/factory -> engine/factory, formats/, render/ (sources only; node_modules not vendored).
- Not copied: app/ (Tauri desktop), skills/, docs/, tests (run upstream's 74 tests against this snapshot: all pass).
- Remotion (render/) is NOT MIT: it has its own source-available licence (free for individuals and small teams, paid
  company licence otherwise). Check https://www.remotion.dev/license before commercial use.
- Local changes: stages/render.py — skip loudness normalisation when the render has no audio stream (silent script + no music crashed ffmpeg loudnorm with exit 234).
- Local change 2: stages/render.py passes `--concurrency=${CF_RENDER_CONCURRENCY:-1}` to remotion. Upstream default (CPU-count tabs of headless Chromium) OOM-killed a 3 GB RAM machine.
- Addition 3 (ClonField, new files): providers/tts/kokoro_onnx.py (Kokoro-82M int8 via kokoro-onnx, SHA-256-verified model download) and providers/stt/faster_whisper.py (CPU int8), registered in the two `__init__.py`. Gives narration + word alignment on Linux/Colab where upstream has only MLX (Apple) and Vosk (Russian).
- Addition 4 (ClonField, new file): providers/image/private.py, the engine's documented local-worker hook. The Studio registers its own ComfyUI generator there for the `states` render mode; cf_factory.run() forces the image provider list to that local worker (or to none), so the OpenAI / Gemini / fal workers in this snapshot are never used by the Studio.
- Local change 5: `providers/image/private.py` binds each Factory job's callback to its own worker, and `stages/frames.py` includes the optional ClonField model/seed identity in frame cache keys.
- Local change 6: `stages/render.py` ignores stale voice files for beats without narration; `stages/align.py` invalidates word timings when the transcription backend, model or language changes.
- Local change 7: `music/library.py` and `music/fetch.py` preserve unavailable tracks when importing, and write the manifest atomically. `formats/what-if/template/WhatIf.tsx` handles an empty timeline and fails rendering explicitly when a texture cannot load.
- Local change 8: standalone jobs synchronize child registration with cancellation; standalone episode creation reserves unique directories atomically; own-format replacement rolls back on any validation exception.
- Local change 9: the Studio passes cancellation to the Remotion process group. The render stage removes incomplete files and replaces the final MP4 only after post-processing succeeds.
- Local change 10: `voice/audio.py` fills gaps before and after narration on the picture clock, so the music plays through a late or short voice track.
