"""Asset Graph (AssetRef.v1, contrato em docs/V9_ASSET_GRAPH_CONTRACT.md): ativos versionados, endereçados por conteúdo.

Layout: `<base>/assets/blobs/<sha256>.<ext>` (imutável, 0o444, gravado uma vez) e `<base>/assets/index.json` (gravação atômica sob lock).
Um ativo (`a_<16hex>`) tem versões (`v_<16hex>`); uma versão aponta para um blob. Publicar COPIA o arquivo para o blob: a origem nunca é
alterada. Consumir uma versão resolve para o caminho do próprio blob (sem cópia). O executor continua sendo cf_dag.py: o cache dele já é
por hash de conteúdo, então trocar v1 por v2 recomputa só o que depende daquela mídia.
Duração de vídeo/áudio só é preenchida quando o ffprobe existe; sem ele fica null (nada é estimado).
"""

import fcntl
import hashlib
import json
import math
import os
import re
import secrets
import shutil
import subprocess
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import cf_jobs

SCHEMA = "AssetRef.v1"
KIND_VALUES = ("image", "video", "audio", "character")
ASSET_ID = re.compile(r"a_[0-9a-f]{16}")
VERSION_ID = re.compile(r"v_[0-9a-f]{16}")
_lock = threading.RLock()


class NotFound(LookupError):
    """Unknown asset or version id (the API answers 404)."""


class InvalidIndex(ValueError):
    """An existing asset index cannot be read safely."""


def folder(base):
    return Path(base) / "assets"


def _index_path(base):
    return folder(base) / "index.json"


@contextmanager
def _write_lock(base):
    root = folder(base).resolve()
    with _lock:
        root.mkdir(parents=True, exist_ok=True)
        with (root / "index.lock").open("a+b") as lease:
            fcntl.flock(lease, fcntl.LOCK_EX)
            yield


def _load(base):
    try:
        data = json.loads(_index_path(base).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"assets": {}, "versions": {}}
    except (OSError, ValueError) as exc:
        raise InvalidIndex("Não foi possível ler o índice de ativos; os dados existentes foram preservados.") from exc
    if not isinstance(data, dict) or not isinstance(data.get("assets"), dict) or not isinstance(data.get("versions"), dict):
        raise InvalidIndex("Índice de ativos inválido; os dados existentes foram preservados.")
    return data


def _save(base, data):
    target = _index_path(base)
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_suffix(f".{secrets.token_hex(6)}.part")
    try:
        partial.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        partial.replace(target)
    finally:
        partial.unlink(missing_ok=True)


def _new_id(prefix, taken):
    while True:
        ident = prefix + secrets.token_hex(8)
        if ident not in taken:
            return ident


def media_kind(path):
    """image | video | audio from the extension (same table the jobs use), or None."""
    return cf_jobs.KINDS.get(Path(path).suffix.lower())


def _inside(path, roots):
    return any(path.is_relative_to(Path(r).resolve()) for r in roots)


def _probe_media(path, kind):
    media = dict(width=None, height=None, duration_s=None, oriented_width=None, oriented_height=None,
                 display_width=None, display_height=None)
    if kind in ("image", "character"):
        try:
            from PIL import Image
            with Image.open(path) as opened:
                media["width"], media["height"] = opened.size
                orientation = opened.getexif().get(274, 1)
                oriented = opened.size[::-1] if orientation in (5, 6, 7, 8) else opened.size
                media["oriented_width"], media["oriented_height"] = oriented
                media["display_width"], media["display_height"] = oriented
        except Exception:
            pass
        return media
    exe = shutil.which("ffprobe")
    if not exe:
        return media
    try:
        out = subprocess.run([exe, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)],
                             capture_output=True, text=True, timeout=30)
        info = json.loads(out.stdout or "{}")
    except (OSError, ValueError, subprocess.SubprocessError):
        return media
    for stream in info.get("streams", []):
        if stream.get("codec_type") != "video" or media["width"] is not None:
            continue
        media["width"], media["height"] = stream.get("width"), stream.get("height")
        try:
            width, height = int(stream["width"]), int(stream["height"])
            rotation = float(next((item["rotation"] for item in stream.get("side_data_list", []) if "rotation" in item),
                                  stream.get("tags", {}).get("rotate", 0))) % 360
            if width <= 0 or height <= 0 or not math.isfinite(rotation):
                continue
            if min(abs(rotation - angle) for angle in (0, 90, 180, 270, 360)) > .01:
                continue
            sar_value = stream.get("sample_aspect_ratio")
            if sar_value in (None, "N/A", "0:1"):
                sar = 1.0
            else:
                numerator, denominator = map(int, sar_value.split(':'))
                sar = numerator / denominator
                if not math.isfinite(sar) or sar <= 0:
                    continue
            rotated = abs(rotation - 90) < .01 or abs(rotation - 270) < .01
            media["oriented_width"], media["oriented_height"] = (height, width) if rotated else (width, height)
            # Width/height describe the displayed aspect ratio in square pixels; fractions are intentional.
            media["display_width"], media["display_height"] = ((height, width * sar) if rotated else (width * sar, height))
        except (KeyError, TypeError, ValueError, ZeroDivisionError, OverflowError):
            pass
    try:
        media["duration_s"] = round(float(info.get("format", {}).get("duration")), 3)
    except (TypeError, ValueError):
        pass
    return media


def oriented_media(path, kind, media):
    """Return display geometry for old assets without modifying their persistent record."""
    old = dict(media or {})
    keys = ("oriented_width", "oriented_height", "display_width", "display_height")
    if all(isinstance(old.get(k), (int, float)) and not isinstance(old[k], bool)
           and math.isfinite(old[k]) and old[k] > 0 for k in keys):
        return old
    found = _probe_media(path, kind)
    for key in keys:
        old[key] = found.get(key)
    return old


def _file_sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while block := handle.read(1 << 20):
            digest.update(block)
    return digest.hexdigest()


def _store_blob(base, source):
    """Copy `source` into the content-addressed store. -> (sha256, storage_ref, bytes). An existing blob is never rewritten."""
    blobs = folder(base) / "blobs"
    blobs.mkdir(parents=True, exist_ok=True)
    digest, size = hashlib.sha256(), 0
    partial = blobs / f".{secrets.token_hex(6)}.part"
    try:
        with source.open("rb") as src, partial.open("wb") as dst:
            while block := src.read(1 << 20):
                digest.update(block)
                dst.write(block)
                size += len(block)
        sha = digest.hexdigest()
        target = blobs / f"{sha}{source.suffix.lower()}"
        if target.exists():
            if target.stat().st_size != size or _file_sha256(target) != sha:
                raise ValueError("O arquivo existente no acervo está corrompido. A publicação foi interrompida.")
            partial.unlink(missing_ok=True)
        else:
            os.chmod(partial, 0o444)
            partial.replace(target)
    except BaseException:
        partial.unlink(missing_ok=True)
        raise
    return sha, f"blobs/{target.name}", size


def _clean_source(source, roots, kind):
    path = Path(source).resolve()
    if not path.is_file():
        raise ValueError("Arquivo de origem não encontrado.")
    if not _inside(path, roots):
        raise ValueError("A origem precisa estar nas pastas de resultados, envios ou elenco.")
    found = media_kind(path)
    if found is None:
        raise ValueError(f"Formato não aceito como ativo: {path.suffix or 'sem extensão'}.")
    if kind is None:
        kind = found
    if kind not in KIND_VALUES:
        raise ValueError(f"Tipo de ativo inválido: {kind}.")
    if kind == "character":
        if found != "image":
            raise ValueError("Um personagem precisa de uma imagem.")
    elif kind != found:
        raise ValueError(f"O arquivo é {found}, não {kind}.")
    if path.stat().st_size <= 0:
        raise ValueError("Arquivo vazio.")
    return path, kind


def _ref(base, asset_id, number, version_id, kind, path, sha, ref, size, parents, producer, recipe, metadata):
    return {"schema": SCHEMA, "asset_id": asset_id, "version_id": version_id, "number": number, "kind": kind,
            "mime": _mime(path), "sha256": sha, "bytes": size, "storage_ref": ref, "parents": parents,
            "producer": {"kind": "upload", "job_id": None, "app": None, "capability_id": None, "graph_run_id": None, **(producer or {})},
            "recipe": {"params": {}, "seed": None, "model_variant": None, **(recipe or {})},
            "media": _probe_media(folder(base) / ref, kind),
            "metadata": {"title": None, "name": None, "description": None, "license": None, "consent": None, "note": None, **(metadata or {})},
            "state": "ready", "created": int(time.time())}


def _mime(path):
    import mimetypes
    if Path(path).suffix.lower() == ".opus":
        return "audio/ogg"
    return mimetypes.guess_type(str(path))[0] or "application/octet-stream"


def _reuse_version(asset, version, producer, recipe, parents):
    """Reuse identical media while recording the job through which it was published."""
    job_id = (producer or {}).get("job_id")
    changed = False
    if job_id and version.get("producer", {}).get("job_id") != job_id:
        publications = version.setdefault("publications", [])
        if not any(item.get("producer", {}).get("job_id") == job_id for item in publications):
            publications.append(dict(producer=dict(producer), recipe=dict(recipe or {}), parents=list(parents or []),
                                     published_at=int(time.time())))
            changed = True
    return dict(asset=asset, version=version, deduplicated=True), changed


def _commit(base, source, roots, kind, asset_id, title, producer, recipe, metadata, parents_extra, only_new_asset, *, reuse_current=True):
    if asset_id:
        known = _load(base)["assets"].get(asset_id)
        if known is None:
            raise NotFound("Ativo não encontrado.")
        kind = known["kind"]
    path, kind = _clean_source(source, roots, kind)
    with _write_lock(base):
        data = _load(base)
        done, changed = _commit_into(base, data, path, kind, asset_id=asset_id, title=title, producer=producer,
                                     recipe=recipe, metadata=metadata, parents_extra=parents_extra,
                                     only_new_asset=only_new_asset, reuse_current=reuse_current)
        if changed:
            _save(base, data)
        return done


def _commit_into(base, data, path, kind, *, asset_id=None, title=None, producer=None, recipe=None, metadata=None,
                 parents_extra=None, only_new_asset=True, reuse_current=True):
    asset = data["assets"].get(asset_id) if asset_id else None
    if asset_id and asset is None:
        raise NotFound("Ativo não encontrado.")
    if asset is not None and kind != asset["kind"]:
        raise ValueError(f"O ativo é {asset['kind']}; o arquivo novo é {kind}.")
    sha, ref, size = _store_blob(base, path)
    if asset is not None:
        current = data["versions"][asset["current"]]
        if reuse_current and current["sha256"] == sha:
            return _reuse_version(asset, current, producer, recipe, parents_extra)
    elif only_new_asset:
        for other in data["assets"].values():
            cur = data["versions"][other["current"]]
            if other["kind"] == kind and cur["sha256"] == sha:
                return _reuse_version(other, cur, producer, recipe, parents_extra)
    parents = list(parents_extra or [])
    if asset is None:
        asset_id = _new_id("a_", data["assets"])
        asset = dict(asset_id=asset_id, kind=kind, title=title or (metadata or {}).get("name") or path.stem,
                     created=int(time.time()), versions=[], current=None)
    else:
        parents.insert(0, dict(asset_id=asset_id, version_id=asset["current"], role="previous"))
    version_id = _new_id("v_", data["versions"])
    meta = {"title": asset["title"], **(metadata or {})}
    version = _ref(base, asset_id, len(asset["versions"]) + 1, version_id, kind, path, sha, ref, size, parents, producer, recipe, meta)
    asset["versions"].append(version_id)
    asset["current"] = version_id
    data["assets"][asset_id] = asset
    data["versions"][version_id] = version
    return dict(asset=asset, version=version, deduplicated=False), True


def publish(base, source, roots, kind=None, title=None, producer=None, recipe=None, metadata=None, parents=None):
    """New asset (version 1) from a file inside `roots`. Same SHA as the current version of an asset of the same kind -> that asset (idempotent).
    -> dict(asset, version, deduplicated)."""
    return _commit(base, source, roots, kind, None, title, producer, recipe, metadata, parents, True)


def add_version(base, asset_id, source, roots, producer=None, recipe=None, metadata=None, parents=None, *, reuse_current=True):
    """Append a version to an asset; `current` moves to it and the previous versions stay resolvable. Same SHA as `current` -> no new version."""
    if not isinstance(asset_id, str) or not ASSET_ID.fullmatch(asset_id):
        raise NotFound("Ativo não encontrado.")
    return _commit(base, source, roots, None, asset_id, None, producer, recipe, metadata, parents, False, reuse_current=reuse_current)


CHROMA_INPUTS = {"background": ("background", ("image", "video")), "matte": ("external_matte", ("video",))}


def publish_chroma_take(base, source, source_version, result, roots, producer, recipe, auxiliary):
    """Keep the source plate and the approved render together, even when approval is retried."""
    return publish_derived_take(base, (source_version, source), result, roots, producer, recipe, auxiliary,
                                {"source": ("video", ("video",)), **CHROMA_INPUTS}, "Composição em chroma")


def publish_derived_take(base, source, result, roots, producer, recipe, auxiliary, fields, note, *, metadata=None):
    """Save a job's video under its source asset with the exact inputs used."""
    with _write_lock(base):
        data = _load(base)
        for version in data["versions"].values():
            if (version.get("producer", {}).get("job_id") == producer["job_id"]
                    and version.get("producer", {}).get("app") == producer["app"]
                    and any(parent.get("role") == "source" for parent in version["parents"])):
                return dict(asset=data["assets"][version["asset_id"]], version=version, deduplicated=True)

        result, _ = _clean_source(result, roots, "video")
        valid = []
        for role, (version_id, path) in {"source": source, **auxiliary}.items():
            field, kinds = fields[role]
            item = data["versions"].get(version_id) if version_id else None
            if (version_id and item is None) or (item is None and path is None):
                raise ValueError(f"A mídia de {field} não está mais disponível. Envie o arquivo novamente.")
            kind = item["kind"] if item else media_kind(path)
            if kind not in kinds:
                raise ValueError(f"Formato inválido para {field}.")
            if item is None:
                path, _ = _clean_source(path, roots, kind)
            else:
                blob = blob_path(base, item)
                try:
                    available = blob.is_file() and blob.stat().st_size == item["bytes"]
                except FileNotFoundError:
                    available = False
                if not available:
                    raise ValueError(f"O arquivo da versão usada em {field} não está disponível no acervo.")
            valid.append((role, field, item, path, kind))

        parents = []
        recipe = {**recipe, "params": {**recipe["params"]}}
        for role, field, item, path, kind in valid:
            if item is None:
                done, _ = _commit_into(base, data, path, kind)
                item = done["version"]
            parents.append(dict(asset_id=item["asset_id"], version_id=item["version_id"], role=role))
            recipe["params"][field] = [item["version_id"]]
        done, _ = _commit_into(base, data, result, "video", asset_id=parents[0]["asset_id"], producer=producer,
                               recipe=recipe, metadata={"note": note, **(metadata or {})},
                               parents_extra=parents, reuse_current=False)
        _save(base, data)
        return done


def publish_cast(base, ident, roots):
    """The picture of a cast character as a `character` asset (metadata.name / description)."""
    import cf_cast
    item = next((i for i in cf_cast.load(base) if i["id"] == ident), None)
    if item is None:
        raise NotFound("Personagem não encontrado.")
    path = cf_cast.image_path(base, item)
    if path is None or not path.is_file():
        raise ValueError("Este personagem não tem imagem para publicar.")
    return publish(base, path, roots, kind="character", title=item["name"], producer=dict(kind="cast"),
                   metadata=dict(name=item["name"], description=item.get("description") or None))


def get(base, asset_id):
    with _lock:
        asset = _load(base)["assets"].get(asset_id)
    if asset is None:
        raise NotFound("Ativo não encontrado.")
    return asset


def get_version(base, version_id):
    with _lock:
        version = _load(base)["versions"].get(version_id)
    if version is None:
        raise NotFound("Versão não encontrada.")
    return version


def list_assets(base):
    """Assets, newest first, each with its `current` version summary."""
    with _lock:
        data = _load(base)
    out = [dict(a, current_version=data["versions"].get(a["current"])) for a in data["assets"].values()]
    return sorted(out, key=lambda a: a["created"], reverse=True)


def versions(base, asset_id):
    """Every AssetRef of an asset, in creation order."""
    with _lock:
        data = _load(base)
    asset = data["assets"].get(asset_id)
    if asset is None:
        raise NotFound("Ativo não encontrado.")
    return [data["versions"][v] for v in asset["versions"]]


def blob_path(base, version):
    return folder(base) / version["storage_ref"]


def resolve_ref(base, ident):
    """`v_…` (exact version) or `a_…` (the version that is `current` right now) -> (blob Path, version AssetRef), or None."""
    if not isinstance(ident, str):
        return None
    with _lock:
        data = _load(base)
    if VERSION_ID.fullmatch(ident):
        version = data["versions"].get(ident)
    elif ASSET_ID.fullmatch(ident):
        asset = data["assets"].get(ident)
        version = data["versions"].get(asset["current"]) if asset else None
    else:
        return None
    if version is None:
        return None
    path = blob_path(base, version)
    try:
        return (path, version) if path.is_file() and path.stat().st_size == version["bytes"] else None
    except FileNotFoundError:
        return None


def resolve(base, ident):
    found = resolve_ref(base, ident)
    return found[0] if found else None


def verify(base, version_id):
    """True when the blob exists and its SHA-256 still matches the version."""
    version = get_version(base, version_id)
    path = blob_path(base, version)
    if not path.is_file():
        return False
    return _file_sha256(path) == version["sha256"]
