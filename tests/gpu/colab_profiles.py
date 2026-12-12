"""Local Colab launcher for google-colab-cli 0.8.1. No MCP server required."""
import argparse
import fcntl
import getpass
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from datetime import datetime, timezone

ROOT = Path(__file__).resolve().parents[2]
CLI = ROOT / "outputs/colab-cli/bin/colab"
PROFILES = ("t4-1", "t4-2", "t4-3", "l4")
CONFIG = Path.home() / ".config/clonfield-colab"


def run_probe(command, env, profile):
    """Keep the hardware report and teardown confirmation, never the CLI transcript."""
    output = ROOT / "outputs" / "colab-checks"
    output.mkdir(parents=True, exist_ok=True)
    report = dict(profile=profile, started=datetime.now(timezone.utc).isoformat(), released=False)
    target = output / f"{profile}.json"
    with subprocess.Popen(command, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          text=True, errors="replace") as process:
        for line in process.stdout:
            print(line, end="", flush=True)
            if line.strip() == "[colab] Session terminated.":
                report["released"] = True
            if line.startswith("CLONFIELD_PROBE "):
                result = json.loads(line.removeprefix("CLONFIELD_PROBE "))
                report["hardware"] = {k: result[k] for k in (
                    "gpu", "vram_gib", "cuda", "torch", "free_gib", "ffmpeg", "ffprobe")}
    report["exit_code"] = process.returncode
    with tempfile.NamedTemporaryFile("w", dir=output, delete=False) as staged:
        json.dump(report, staged, indent=2)
    os.replace(staged.name, target)
    print("Relatório salvo em", target)
    if not report["released"]:
        raise SystemExit(f"Encerramento sem confirmação. Confira as sessões do perfil {profile}.")
    if process.returncode or "hardware" not in report:
        raise SystemExit("Teste de hardware incompleto.")


def login(path):
    # Use the CLI's pinned OAuth client and remote redirect, hiding typed codes.
    from colab_cli import auth
    from importlib.resources import files

    if not sys.stdin.isatty():
        raise SystemExit("Faça login no terminal local interativo.")
    config = json.loads(files("colab_cli").joinpath("oauth_config.json").read_text())
    auth.input = getpass.getpass
    try:
        credentials = auth._run_remote_flow(config)
    except Exception:
        raise SystemExit("Autorização não concluída. Reinicie o login local.") from None
    if not credentials.refresh_token:
        raise SystemExit("Google não retornou uma autorização renovável.")
    data = json.loads(credentials.to_json())
    data["type"] = "authorized_user"
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as staged:
        json.dump(data, staged)
    os.replace(staged.name, path)


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description="Perfis Colab do ClonField")
    parser.add_argument("action", choices=["status", "login", "setup", "usage", "sessions", "probe", "run", "stop"])
    parser.add_argument("profile", nargs="?", choices=PROFILES, default="t4-1")
    parser.add_argument("--script", type=Path)
    parser.add_argument("--allow-l4", action="store_true")
    args = parser.parse_args()
    if args.action == "status":
        for name in PROFILES:
            saved = (CONFIG / name / "adc.json").is_file()
            print(name, "credencial local presente" if saved else "login pendente")
        return
    if args.action == "setup":
        for name in PROFILES:
            if not (CONFIG / name / "adc.json").exists():
                print(f"Autorize o perfil {name} no Google.", flush=True)
                subprocess.run([sys.executable, __file__, "login", name], check=True)
        return
    folder = CONFIG / args.profile
    creds = folder / "adc.json"
    if args.action == "login":
        if creds.exists():
            raise SystemExit("Perfil já configurado. Preserve os dados e encerre sessões antes de trocar de conta.")
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        login(creds)
        print("Autorização salva para", args.profile)
        return
    session = "clonfield-" + args.profile
    command = [str(CLI), "--auth", "adc", "--config", str(folder / "sessions.json")]
    if args.action in ("probe", "run"):
        if args.profile == "l4" and not args.allow_l4:
            raise SystemExit("L4 bloqueada. Para uso pago deliberado, informe --allow-l4.")
        script = Path(__file__).with_name("colab_probe.py") if args.action == "probe" else args.script
        if not script or not script.is_file() or script.suffix != ".py":
            raise SystemExit("Informe um arquivo Python existente com --script.")
        gpu = "L4" if args.profile == "l4" else "T4"
        command.extend(["run", "-s", session, "--gpu", gpu, "--timeout", "120", str(script.resolve())])
        if args.action == "probe":
            command.append(gpu)
    elif args.action == "stop":
        command.extend(["stop", "-s", session])
    else:
        command.append(args.action)
    if not creds.is_file():
        raise SystemExit(f"Login pendente para {args.profile}.")
    env = dict(os.environ, GOOGLE_APPLICATION_CREDENTIALS=str(creds))
    if args.action in ("probe", "run"):
        lock = (folder / "run.lock").open("a")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("Já existe uma execução neste perfil.") from None
        sessions = folder / "sessions.json"
        if sessions.exists() and session in json.loads(sessions.read_text() or "{}"):
            raise SystemExit(f"Sessão {session} já registrada. Confira as sessões antes de iniciar outra.")
        if args.action == "probe":
            return run_probe(command, env, args.profile)
        os.set_inheritable(lock.fileno(), True)
    os.execve(CLI, command, env)


if __name__ == "__main__":
    main()
