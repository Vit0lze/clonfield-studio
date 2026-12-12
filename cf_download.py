"""Resumable downloads that report bytes and give up when the server goes quiet."""

import fcntl
import hashlib
import json
import os
import re
import time
import threading
from pathlib import Path
from urllib.parse import urlparse

import requests

HF_HOSTS = ("huggingface.co",)


class DownloadError(RuntimeError):
    pass


def hf_url(repo, filename, revision="main"):
    return f"https://huggingface.co/{repo}/resolve/{revision}/{filename}"


def human(size):
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024


def fetch(url, dest, progress=None, label=None, token=None, attempts=4, stall=45, chunk=1 << 20):
    """Serialize writers to a destination across threads and processes."""
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with dest.with_name(dest.name + ".download.lock").open("a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            return _fetch_locked(url, dest, progress, label, token, attempts, stall, chunk)
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def _fetch_locked(url, dest, progress=None, label=None, token=None, attempts=4, stall=45, chunk=1 << 20):
    """Download url to dest through a .part file. A read that stays silent for `stall` seconds is retried
    with a Range request; after `attempts` failures the error says which file stopped."""
    dest, label = Path(dest), label or Path(dest).name
    dest.parent.mkdir(parents=True, exist_ok=True)
    partial = dest.with_suffix(dest.suffix + ".part")
    metadata = partial.with_name(partial.name + ".json")
    url_hash = hashlib.sha256((url + "\0" + (token or "")).encode("utf-8")).hexdigest()

    def discard():
        partial.unlink(missing_ok=True)
        metadata.unlink(missing_ok=True)

    def strong_etag(value):
        return value if isinstance(value, str) and re.fullmatch(r'"[^"\\\r\n]*"', value) else None

    def read_identity():
        try:
            item = json.loads(metadata.read_text(encoding="utf-8"))
            return strong_etag(item.get("etag")) if item.get("url_sha256") == url_hash else None
        except (OSError, ValueError, TypeError, AttributeError):
            return None

    def write_identity(etag):
        if etag:
            temporary = metadata.with_name(metadata.name + ".tmp")
            temporary.write_text(json.dumps({"url_sha256": url_hash, "etag": etag}), encoding="utf-8")
            temporary.replace(metadata)
        else:
            metadata.unlink(missing_ok=True)

    headers = {"Accept-Encoding": "identity"}
    host = urlparse(url).hostname or ""
    trusted_hosts = (*HF_HOSTS, "civitai.com")
    if token and any(host == domain or host.endswith("." + domain) for domain in trusted_hosts):
        headers["Authorization"] = f"Bearer {token}"
    last_error = None
    for attempt in range(1, attempts + 1):
        have = partial.stat().st_size if partial.exists() else 0
        identity = read_identity() if have else None
        if have and not identity:
            discard()
            have = 0
        request_headers = dict(headers, **({"Range": f"bytes={have}-", "If-Range": identity} if have else {}))
        try:
            with requests.get(url, headers=request_headers, stream=True, timeout=(15, stall)) as response:
                response_etag = strong_etag(response.headers.get("ETag"))
                if response.status_code == 416:
                    match = re.fullmatch(r"bytes \*/(\d+)", response.headers.get("Content-Range", ""), re.IGNORECASE)
                    if have and match and int(match.group(1)) == have and response_etag == identity:
                        break  # the partial is complete by length; callers still verify hashes where available
                    discard()
                    raise requests.ConnectionError("Range recusado sem comprovar o tamanho do arquivo; reiniciando.")
                response.raise_for_status()
                if response.headers.get("Content-Encoding", "identity").lower() != "identity":
                    discard()
                    raise requests.ConnectionError("O servidor retornou conteúdo comprimido sem permitir uma retomada por bytes.")
                if have and response.status_code == 206 and response_etag != identity:
                    discard()
                    raise requests.ConnectionError("O arquivo mudou durante a retomada; reiniciando.")
                if have and response.status_code != 206:
                    have = 0
                    discard()
                if not have:
                    write_identity(response_etag)
                length_value = response.headers.get("Content-Length")
                try:
                    length = int(length_value) if length_value is not None else None
                    if length is not None and length < 0:
                        raise ValueError
                except ValueError:
                    discard()
                    raise requests.ConnectionError("Content-Length inválido; reiniciando.") from None
                total = have + length if length is not None else 0
                expected_end = None
                if response.status_code == 206:
                    match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", response.headers.get("Content-Range", ""), re.IGNORECASE)
                    if not match:
                        discard()
                        raise requests.ConnectionError("Content-Range ausente ou inválido; reiniciando.")
                    first, last, total = map(int, match.groups())
                    if first != have or first > last or last >= total or (length is not None and length != last - first + 1):
                        discard()
                        raise requests.ConnectionError("Content-Range incompatível com o arquivo parcial; reiniciando.")
                    expected_end = last + 1
                window, seen = time.monotonic(), have
                with partial.open("ab" if have else "wb") as handle:
                    for block in response.iter_content(chunk):
                        handle.write(block)
                        have += len(block)
                        now = time.monotonic()
                        if progress and now - window >= 1:
                            speed = (have - seen) / (now - window)
                            window, seen = now, have
                            eta = f" · faltam {int((total - have) / speed // 60)} min" if total and speed else ""
                            share = f"{have / total:.0%} de {human(total)}" if total else human(have)
                            progress(0.1, desc=f"Baixando {label} · {share} · {human(speed)}/s{eta}")
                if expected_end is not None and have != expected_end:
                    if have > expected_end:
                        discard()
                    raise requests.ConnectionError(f"Resposta parcial com tamanho incorreto: {have} de {expected_end} bytes.")
                if total and have != total:
                    if have > total:
                        discard()
                    raise requests.ConnectionError(f"{have} de {total} bytes")
            break
        except (requests.RequestException, OSError) as exc:
            last_error = exc
            if isinstance(exc, requests.HTTPError) and exc.response is not None and exc.response.status_code in (401, 403, 404):
                raise DownloadError(f"{label}: acesso negado ou arquivo inexistente (HTTP {exc.response.status_code}). "
                                    "Confira o token e as condições do modelo.") from None
            if progress:
                progress(0.1, desc=f"Conexão parou em {label}; tentativa {attempt + 1}/{attempts}")
            time.sleep(min(2 ** attempt, 10))
    else:
        raise DownloadError(f"{label}: o download parou após {attempts} tentativas ({last_error}). "
                            "O progresso fica salvo; execute de novo para continuar.")
    if not partial.exists() or not partial.stat().st_size:
        raise DownloadError(f"{label}: arquivo vazio.")
    partial.replace(dest)
    metadata.unlink(missing_ok=True)
    return dest


def fetch_hf(repo, filename, dest, revision="main", token=None, **options):
    return fetch(hf_url(repo, filename, revision), dest, token=token, label=Path(filename).name, **options)


# Cache only successful checks, keyed by filesystem identity and timestamps (not pathname alone).
_verified = {}
_verified_lock = threading.Lock()


def verify_weight(path, expected_size, sha_prefix):
    """Check published approximate size and SHA-256 prefix, detecting replacement during hashing."""
    path = Path(path)
    if not isinstance(sha_prefix, str) or not re.fullmatch(r"[0-9a-fA-F]{8,64}", sha_prefix):
        raise ValueError(f"SHA-256 publicado inválido para {path.name}.")

    def identity(stat):
        return (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)

    with path.open("rb") as handle:
        before = identity(os.fstat(handle.fileno()))
        if abs(before[2] - expected_size) > max(8_000_000, expected_size // 50):
            raise ValueError(f"{path.name} tem tamanho diferente do publicado; arquivo preservado.")
        key = (*before, expected_size, sha_prefix.lower())
        with _verified_lock:
            cached = key in _verified
        if not cached:
            digest = hashlib.sha256()
            for block in iter(lambda: handle.read(1 << 20), b""):
                digest.update(block)
            if identity(os.fstat(handle.fileno())) != before or identity(path.stat()) != before:
                raise ValueError(f"{path.name} mudou durante a verificação; tente novamente.")
            if not digest.hexdigest().startswith(sha_prefix.lower()):
                raise ValueError(f"{path.name} não confere com o SHA-256 publicado; arquivo preservado.")
            with _verified_lock:
                if len(_verified) >= 128:
                    _verified.clear()
                _verified[key] = True
        elif identity(path.stat()) != before:
            raise ValueError(f"{path.name} mudou durante a verificação; tente novamente.")
