"""Fetch version-pinned Civitai files into a runtime cache."""

import argparse
import hashlib
import json
import os
import time
from pathlib import Path, PurePosixPath
from urllib.parse import urljoin, urlsplit

import requests

ROOT = Path(__file__).resolve().parent
# civitai.red lists the full catalog (adult models included); civitai.com hides them. Override with CLONFIELD_CIVITAI_HOST.
HOST = os.environ.get("CLONFIELD_CIVITAI_HOST", "civitai.red")
API = f"https://{HOST}"


def sha256_matches(path, expected):
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest().casefold() == str(expected).casefold()


class CivitaiHTTPError(ValueError):
    def __init__(self, status):
        self.status = status
        super().__init__(f"Civitai retornou HTTP {status}. Verifique acesso à versão e ao arquivo.")


def catalog():
    return json.loads((ROOT / "assets.json").read_text())


def request(session, url, token, stream=False, byte_range=None, timeout=(20, 120)):
    # Only send the Civitai bearer to the original API origin, never to a CDN.
    for _ in range(7):
        target = urlsplit(url)
        if target.scheme != "https" or target.username or target.password:
            raise ValueError("Redirecionamento inválido.")
        headers = {"Authorization": f"Bearer {token}"} if token and target.netloc == HOST else {}
        if byte_range:
            headers.update({"Range": byte_range, "Accept-Encoding": "identity"})
        response = session.get(url, headers=headers, allow_redirects=False, stream=stream, timeout=timeout)
        if response.is_redirect:
            url = urljoin(url, response.headers["Location"])
            response.close()
            continue
        if not response.ok:
            status = response.status_code
            response.close()
            raise CivitaiHTTPError(status)
        return response
    raise ValueError("Redirecionamentos demais no download.")


def fetch(session, entry, token, root):
    version = entry["version"]
    with request(session, f"{API}/api/v1/model-versions/{version}", token) as response:
        metadata = response.json()
    files = metadata.get("files") or []
    category = (metadata.get("model") or {}).get("type", "").casefold()
    model_files = [file for file in files if file.get("type") == "Model"]
    candidates = model_files or files
    if entry.get("workflow"):
        candidates = [file for file in files if str(file.get("name", "")).lower().endswith((".json", ".zip", ".png"))]
    candidates = [file for file in candidates if Path(str(file.get("name", ""))).suffix.lower()
                  in {".safetensors", ".json", ".zip", ".png"}]
    if not candidates:
        raise ValueError("A versão não lista arquivo em formato suportado.")
    file = next((item for item in candidates if item.get("primary")), candidates[0])
    name = PurePosixPath(file["name"].replace("\\", "/")).name
    subdir = "civitai/workflows" if entry.get("workflow") else "civitai/models"
    if not entry.get("workflow") and category in {"lora", "locon"} and name.lower().endswith(".safetensors"):
        subdir = "loras"
    destination = root / subdir / f"{version}-{name}"
    destination.parent.mkdir(parents=True, exist_ok=True)
    expected = next((value for key, value in (file.get("hashes") or {}).items() if key.upper() == "SHA256"), None)
    if destination.is_file() and destination.stat().st_size:
        if expected and not sha256_matches(destination, expected):
            raise ValueError("O arquivo existente não confere com o SHA-256 da versão.")
        return destination
    partial = destination.with_suffix(destination.suffix + ".part")
    try:
        url = file.get("downloadUrl") or f"{API}/api/download/models/{version}"
        parsed = urlsplit(url)
        if parsed.scheme != "https" or parsed.netloc not in {"civitai.com", "www.civitai.com", "civitai.red"}:
            raise ValueError("URL inicial de download fora dos domínios Civitai.")
        if parsed.netloc != HOST:
            url = parsed._replace(netloc=HOST).geturl()
        digest = hashlib.sha256()
        print(f"{version}: iniciando transferência de {name}", flush=True)
        with request(session, url, token, stream=True) as response, partial.open("wb") as output:
            if response.headers.get("Content-Type", "").startswith(("text/html", "text/plain")):
                raise ValueError("O servidor retornou uma página em vez do arquivo.")
            received = 0
            last_report = time.monotonic()
            for chunk in response.iter_content(1024 * 1024):
                output.write(chunk)
                digest.update(chunk)
                received += len(chunk)
                now = time.monotonic()
                if now - last_report >= 5:
                    print(f"{version}: {received / 1024**2:.1f} MiB recebidos", flush=True)
                    last_report = now
        if not partial.stat().st_size:
            raise ValueError("Arquivo vazio.")
        if expected and digest.hexdigest().casefold() != expected.casefold():
            raise ValueError("SHA-256 diferente do metadado da versão.")
        partial.replace(destination)
    finally:
        partial.unlink(missing_ok=True)
    return destination


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--version", type=int, action="append", help="Selecione versões específicas.")
    parser.add_argument("--root", type=Path, default=Path(os.environ.get("CLONFIELD_DIR", "/content/ClonField_Lab")))
    args = parser.parse_args()
    token = os.environ.get("CIVITAI_TOKEN")
    if not token:
        print("CIVITAI_TOKEN ausente. Downloads Civitai pulados.")
        return
    entries = catalog()
    requested = set(args.version or [])
    unknown = requested - {entry["version"] for entry in entries}
    if unknown:
        parser.error("versões fora do catálogo fixado: " + ", ".join(map(str, sorted(unknown))))
    selected = [entry for entry in entries if not requested or entry["version"] in requested]
    print(f"Civitai: preparando {len(selected)} versão(ões).", flush=True)
    failed = 0
    with requests.Session() as session:
        for index, entry in enumerate(selected, 1):
            print(f'[{index}/{len(selected)}] {entry["version"]}: consultando versão', flush=True)
            try:
                dest = fetch(session, entry, token, args.root)
                print(f'{entry["version"]}: {dest.relative_to(args.root)}', flush=True)
            except requests.RequestException:
                failed += 1
                print(f'{entry["version"]}: falha de rede; rode novamente para tentar os pendentes.', flush=True)
            except (KeyError, ValueError, OSError) as exc:
                failed += 1
                print(f'{entry["version"]}: {type(exc).__name__}: {str(exc) if type(exc) is ValueError else "falha no arquivo ou no metadado"}', flush=True)
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
