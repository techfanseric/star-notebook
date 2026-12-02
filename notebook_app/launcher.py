"""Open the personal library from Finder, starting its local services as needed."""

import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from urllib.error import URLError
from urllib.parse import quote

from .guide_auth import sign_ticket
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


def ready(web_url):
    if not (ROOT / ".local/personal/keys.json").is_file():
        return False
    try:
        with HTTP.open(web_url + "/api/health", timeout=2) as reply:
            return reply.status == 200
    except (OSError, URLError, ValueError):
        return False


def guide_ready(guide_url):
    try:
        with HTTP.open(guide_url + "/assist", timeout=2) as reply:
            return reply.status == 200
    except (OSError, URLError, ValueError):
        return False


def ensure_guide_key():
    """Create the local handoff key before the guide container starts."""
    path = ROOT / ".local/guide.key"
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with exclusive(path.parent):
        try:
            key = path.read_text(encoding="ascii").strip()
        except FileNotFoundError:
            key = None
        except UnicodeDecodeError as error:
            raise RuntimeError(
                "本机入口密钥文件损坏，请检查 .local/guide.key。"
            ) from error
        if key is not None and not re.fullmatch(
            r"[A-Za-z0-9_-]{40,128}", key
        ):
            raise RuntimeError("本机入口密钥文件损坏，请检查 .local/guide.key。")
        if key is not None:
            return key
        key = secrets.token_urlsafe(48)
        fd, temporary = tempfile.mkstemp(prefix=".guide-key-", dir=path.parent)
        try:
            with os.fdopen(fd, "w", encoding="ascii") as handle:
                handle.write(key + "\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(temporary, 0o600)
            os.replace(temporary, path)
        finally:
            try:
                os.unlink(temporary)
            except FileNotFoundError:
                pass
        return key


def native_ticket():
    return sign_ticket(
        ensure_guide_key(), "native-login", int(time.time()) + 90
    )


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


def open_personal(web_url, guide_url=None, ticket=None):
    # LaunchServices receives the URL over stdin, away from process arguments.
    # Start on Karakeep's native Hybrid search so a natural-language question
    # can be entered immediately. Home remains one click away in the sidebar.
    destination_url = web_url + "/dashboard/search?mode=hybrid"
    if guide_url and ticket:
        destination_url = guide_url + "/native-login?ticket=" + quote(ticket, safe="")

    # Values are generated locally or loaded from the local .env. Escape them
    # before embedding into the AppleScript source sent through stdin.
    destination_url = destination_url.replace("\\", "\\\\").replace('"', '\\"')
    script = (
        'use framework "AppKit"\n'
        f"set destination to current application's NSURL's URLWithString:\"{destination_url}\"\n"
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
    web_url = local_url("WEB_PORT", 13871)
    guide_url = local_url("GUIDE_PORT", 13872)
    ticket = native_ticket()
    if not ready(web_url) or not guide_ready(guide_url):
        start_services()
        for _ in range(30):
            if ready(web_url) and guide_ready(guide_url):
                break
            time.sleep(1)
        else:
            raise RuntimeError(
                "收藏入口暂时无法连接，请检查 Docker Desktop 中的 guide 服务。"
            )
    open_personal(web_url, guide_url, ticket)
    print("已在默认浏览器打开 Karakeep 收藏库。")


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, OSError, ValueError, subprocess.CalledProcessError) as error:
        sys.exit(str(error))
