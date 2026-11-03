#!/usr/bin/env python3
"""Доставка релиза CareerVibe на сервер по SSH.

Скрипт нужен потому, что GitHub-токен только на чтение и `git push` недоступен:
код едет архивом, на сервере распаковывается и устанавливается (первый раз —
`bootstrap.sh`, дальше — `release.sh`).

Запуск (локально, из корня проекта):

    .venv-ops/bin/python deploy/remote-deploy.py --host 45.12.236.89 --password '...'

Параметры берутся из аргументов или переменных DEPLOY_HOST / DEPLOY_PASSWORD.
На сервере должны быть root-права: скрипт сам вызывает bootstrap/release.
"""
from __future__ import annotations

import argparse
import os
import sys
import tarfile
import tempfile
import time
from pathlib import Path

import paramiko

PROJECT_ROOT = Path(__file__).resolve().parent.parent
EXCLUDE = {
    ".git", ".venv", ".venv-ops", "instance", "screenshots",
    "__pycache__", ".pytest_cache", ".ruff_cache", ".dsh", ".dsh-pyenv",
}
EXCLUDE_FILES = {".env"}


def project_files() -> list[Path]:
    """Файлы проекта: список из git, а если репозитория нет — обход дерева."""
    try:
        import subprocess

        result = subprocess.run(
            ["git", "-C", str(PROJECT_ROOT), "ls-files", "-z"],
            capture_output=True,
            check=True,
            timeout=30,
        )
        names = [name for name in result.stdout.decode().split("\0") if name]
        files = [PROJECT_ROOT / name for name in names]
        return [path for path in files if path.is_file()]
    except (OSError, subprocess.SubprocessError):
        return [path for path in PROJECT_ROOT.rglob("*") if path.is_file()]


def build_archive(destination: Path) -> Path:
    with tarfile.open(destination, "w:gz") as archive:
        for path in sorted(project_files()):
            relative = path.relative_to(PROJECT_ROOT)
            if any(part in EXCLUDE for part in relative.parts):
                continue
            if path.name in EXCLUDE_FILES:
                continue
            archive.add(path, arcname=str(relative))
    return destination


def run(ssh: paramiko.SSHClient, command: str, label: str = "", check: bool = True) -> tuple[int, str]:
    if label:
        print(f"\n==> {label}", flush=True)
    stdin, stdout, stderr = ssh.exec_command(command, get_pty=True, timeout=1800)
    output = []
    for line in iter(stdout.readline, ""):
        print(line, end="", flush=True)
        output.append(line)
    code = stdout.channel.recv_exit_status()
    errors = stderr.read().decode("utf-8", "replace")
    if errors.strip():
        print(errors, file=sys.stderr)
    if check and code != 0:
        raise SystemExit(f"команда завершилась с кодом {code}: {command}")
    return code, "".join(output)


def main() -> int:
    parser = argparse.ArgumentParser(description="Деплой CareerVibe по SSH")
    parser.add_argument("--host", default=os.environ.get("DEPLOY_HOST", ""))
    parser.add_argument("--port", type=int, default=int(os.environ.get("DEPLOY_PORT", 22)))
    parser.add_argument("--user", default=os.environ.get("DEPLOY_USER", "root"))
    parser.add_argument("--password", default=os.environ.get("DEPLOY_PASSWORD", ""))
    parser.add_argument("--key", default=os.environ.get("DEPLOY_KEY", ""))
    parser.add_argument("--seed", action="store_true", help="Залить демо-данные после установки")
    args = parser.parse_args()

    if not args.host:
        parser.error("укажите --host или DEPLOY_HOST")
    if not args.password and not args.key:
        parser.error("укажите --password/--key или DEPLOY_PASSWORD/DEPLOY_KEY")

    print(f"Собираем архив из {PROJECT_ROOT}")
    with tempfile.TemporaryDirectory() as tmp:
        archive = build_archive(Path(tmp) / "careervibe.tar.gz")
        size = archive.stat().st_size
        print(f"Архив: {size / 1024:.0f} КБ")

        ssh = paramiko.SSHClient()
        ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        print(f"Подключаемся к {args.user}@{args.host}:{args.port}")
        connect_kwargs = {
            "hostname": args.host,
            "port": args.port,
            "username": args.user,
            "timeout": 30,
            "banner_timeout": 30,
            "auth_timeout": 30,
            "allow_agent": False,
            "look_for_keys": False,
        }
        if args.key:
            connect_kwargs["key_filename"] = args.key
        else:
            connect_kwargs["password"] = args.password

        ssh.connect(**connect_kwargs)
        print("Соединение установлено")

        try:
            stamp = time.strftime("%Y%m%d-%H%M%S")
            remote_archive = f"/tmp/careervibe-{stamp}.tar.gz"
            remote_dir = f"/tmp/careervibe-release-{stamp}"

            sftp = ssh.open_sftp()
            print(f"Загружаем {remote_archive}")
            sftp.put(str(archive), remote_archive)
            sftp.close()

            run(ssh, f"mkdir -p {remote_dir} && tar xzf {remote_archive} -C {remote_dir}", "Распаковываем")
            run(ssh, f"chmod +x {remote_dir}/deploy/*.sh", "Права на скрипты", check=False)

            _, probe = run(ssh, "test -d /opt/careervibe/careervibe && echo installed || echo fresh", check=False)
            installed = "installed" in probe

            if installed:
                run(ssh, f"bash {remote_dir}/deploy/release.sh {remote_dir}", "Обновляем установку")
            else:
                run(ssh, f"bash {remote_dir}/deploy/bootstrap.sh {remote_dir}", "Первая установка")

            if args.seed:
                run(
                    ssh,
                    "sudo -u careervibe env FLASK_APP=manage /opt/careervibe/.venv/bin/flask seed",
                    "Демо-данные",
                    check=False,
                )

            run(ssh, "systemctl --no-pager --lines=0 status careervibe | head -6", "Состояние сервиса", check=False)
            run(ssh, "curl -fsS --max-time 5 http://127.0.0.1:8000/healthz", "Проверка /healthz", check=False)
            run(ssh, "curl -fsS -o /dev/null -w '%{http_code}\\n' -H 'Host: careervibe.ru' http://127.0.0.1/",
                "Проверка через nginx", check=False)
            run(ssh, f"rm -rf {remote_dir} {remote_archive}", "Убираем временные файлы", check=False)
        finally:
            ssh.close()

    print("\nГотово.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
