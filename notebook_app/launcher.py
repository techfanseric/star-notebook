"""Open the personal library from Finder, starting its local services as needed."""

import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.error import URLError

from .guide_auth import sign
from .local import HTTP, ROOT, exclusive


def local_url(name, default_port):
    value = os.environ.get(name)
    if not value and (ROOT / ".env").exists():
        for line in (ROOT / ".env").read_text().splitlines():
            key, _, setting = line.partition("=")
            if key.strip() == name:
                value = setting.strip().strip("\"'")
                break
    return f"http://127.0.0.1:{int(value or default_port)}"


def ready(guide_url, web_url):
    if not (ROOT / ".local/personal/keys.json").is_file():
        return False
    try:
        with HTTP.open(guide_url + "/api/state", timeout=2) as reply:
            state = json.load(reply)
        if not isinstance(state, dict) or not isinstance(state.get("personal"), bool):
            return False
        with HTTP.open(web_url + "/api/health", timeout=2) as reply:
            return reply.status == 200
    except (OSError, URLError, ValueError):
        return False


def docker_ready():
    result = subprocess.run(
        ["docker", "info", "--format", "{{.ServerVersion}}"],
        check=False,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return result.returncode == 0


def start_services():
    if not shutil.which("docker"):
        raise RuntimeError(
            "请安装并打开 Docker Desktop，然后再次双击「打开我的收藏」。"
        )
    if not docker_ready():
        print("正在打开 Docker Desktop，请稍候。", flush=True)
        result = subprocess.run(
            ["open", "-g", "-a", "Docker"], stderr=subprocess.DEVNULL, check=False
        )
        if result.returncode:
            raise RuntimeError(
                "请安装或打开 Docker Desktop，然后再次双击「打开我的收藏」。"
            )
        for _ in range(60):
            time.sleep(2)
            if docker_ready():
                break
        else:
            raise RuntimeError("Docker Desktop 仍在启动。准备就绪后请再次双击入口。")
    print("正在启动收藏库，首次启动需要下载组件。", flush=True)
    result = subprocess.run(
        [ROOT / "bin/start"],
        cwd=ROOT,
        env=dict(os.environ, NOTEBOOK_PROFILE="personal"),
        stderr=subprocess.STDOUT,
        check=False,
    )
    if result.returncode:
        raise RuntimeError(
            "收藏库启动失败。请检查 Docker Desktop 正在运行、网络可用，然后再次打开。"
        )


def launcher_key(folder):
    folder.mkdir(mode=0o700, exist_ok=True)
    path = folder / "guide.key"
    with exclusive(folder):
        if not path.exists():
            with NamedTemporaryFile(mode="w", dir=folder, delete=False) as temp:
                temp.write(secrets.token_urlsafe(32) + "\n")
            Path(temp.name).replace(path)
        key = path.read_text().strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{40,128}", key):
        raise RuntimeError("本机入口密钥文件损坏，请检查 .local/guide.key。")
    return key


def open_personal(guide_url, key):
    # LaunchServices receives the URL over stdin, away from process arguments.
    script = (
        'use framework "AppKit"\n'
        f"set destination to current application's NSURL's URLWithString:\"{guide_url}/#key={key}\"\n"
        "set opened to current application's NSWorkspace's sharedWorkspace()'s openURL:destination\n"
        'if not (opened as boolean) then error "浏览器未能打开收藏库。"\n'
    )
    result = subprocess.run(
        ["/usr/bin/osascript", "-"],
        input=script,
        text=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    if result.returncode:
        raise RuntimeError(
            "系统未能打开默认浏览器，请检查 Mac 的默认浏览器设置后再试。"
        )


def main():
    os.umask(0o077)
    guide_url = local_url("GUIDE_PORT", 13872)
    web_url = local_url("WEB_PORT", 13871)
    if not ready(guide_url, web_url):
        start_services()
        for _ in range(30):
            if ready(guide_url, web_url):
                break
            time.sleep(1)
        else:
            raise RuntimeError(
                "收藏入口暂时无法连接，请检查 Docker Desktop 中的 guide 服务。"
            )
    ticket = sign(launcher_key(ROOT / ".local"), "launch", int(time.time()) + 120)
    open_personal(guide_url, ticket)
    print("已在默认浏览器打开收藏库。")


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, OSError, ValueError, subprocess.CalledProcessError) as error:
        sys.exit(str(error))
