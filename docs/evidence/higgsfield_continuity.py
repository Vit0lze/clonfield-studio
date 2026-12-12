"""Measure the local reference inventory and an optional ClonField export."""
import argparse
import csv
import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import cf_refine


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inventory", type=Path)
    parser.add_argument("media_root", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--compare", type=Path)
    args = parser.parse_args()
    root = args.media_root.resolve()
    references = json.loads(args.inventory.read_text(encoding="utf-8"))["references"]
    inputs = [(item["id"], (root / item["source"]).resolve(), item["source_sha256"]) for item in references]
    if any(not path.is_relative_to(root) for _, path, _ in inputs):
        parser.error("a origem de cada referência precisa ficar dentro de media_root")
    if args.compare:
        inputs.append((f"ClonField-{args.compare.stem}", args.compare, None))
    names = [ident for ident, _, _ in inputs]
    if any(Path(name).name != name or name in (".", "..") for name in names) or len(set(names)) != len(names):
        parser.error("o inventário tem identificadores inválidos ou repetidos")
    args.output.mkdir(parents=True, exist_ok=True)
    rows = []
    for ident, path, expected in inputs:
        sha = None
        try:
            with path.open("rb") as media:
                sha = hashlib.file_digest(media, "sha256").hexdigest()
            if expected and sha != expected:
                raise ValueError("O arquivo mudou desde a criação do inventário.")
            report = cf_refine.video_quality(path, lambda: None)
            row = dict(id=ident, frames=report["frame_count"], duracao_s=round(report["duration"], 3),
                       congelamentos=len(report["freeze"]), escuros=len(report["black"]),
                       oscilacoes=len(report["flicker"]), lacunas=len(report["gaps"]), estado=report["status"])
        except (OSError, ValueError, TimeoutError) as exc:
            report, row = {"error": str(exc)}, dict(id=ident, estado="incompleto")
        (args.output / f"{ident}.json").write_text(
            json.dumps(dict(id=ident, source_sha256=sha, **report), ensure_ascii=False, indent=2), encoding="utf-8")
        print(ident, row["estado"], flush=True)
        rows.append(row)
    headers = ("id", "frames", "duracao_s", "congelamentos", "escuros", "oscilacoes", "lacunas", "estado")
    with (args.output / "indice.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, headers)
        writer.writeheader()
        writer.writerows(rows)


if __name__ == "__main__":
    main()
