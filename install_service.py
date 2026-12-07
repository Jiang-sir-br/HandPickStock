"""把服务注册成 Windows 系统服务（基于 nssm）。

中文提示全部放在这里，对应的 .bat 保持纯 ASCII —— cmd 按 OEM 代码页解析批处理，
UTF-8 的中文字节会把引号和换行吞掉，整个脚本会错位成"命令不存在"。

用法：
    python install_service.py               # 安装并启动，默认 8000 端口
    python install_service.py 8010          # 指定端口
    python install_service.py --check       # 只做体检，不改动系统（不需要管理员）
    python install_service.py --remove      # 停止并卸载服务

关于 nssm 的两个坑（都踩过了）：
  * `nssm version` 会挂住不返回，不能用它做可用性探测；
  * nssm 的输出是 UTF-16LE，按 UTF-8 解码会得到 "C a n ' t" 这种乱码。
"""

from __future__ import annotations

import argparse
import ctypes
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
NSSM = ROOT / "nssm.exe"
SERVICE = "ShapePatternScreener"
DISPLAY = "Shape Pattern Screener"

NSSM_SOURCES = [
    "https://nssm.cc/release/nssm-2.24.zip",
    "https://raw.githubusercontent.com/kirillkovalenko/nssm/master/nssm-2.24.zip",
]

MIN_NSSM_BYTES = 100_000        # 正常 nssm.exe 约 331 KB，太小说明下到的是错误页


# ------------------------------------------------------------------ 基础

def is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def say(msg: str = "") -> None:
    print(msg, flush=True)


def fail(msg: str, code: int = 1) -> int:
    say()
    say(f"[失败] {msg}")
    return code


def _decode(raw: bytes) -> str:
    """nssm 走控制台 API，输出是 UTF-16LE；python 自己的输出是 UTF-8。"""
    if not raw:
        return ""
    if raw.count(b"\x00") > len(raw) // 4:
        try:
            return raw.decode("utf-16-le", "replace")
        except Exception:
            pass
    return raw.decode("utf-8", "replace")


def run(args: list[str], timeout: int = 60) -> tuple[int, str]:
    """执行命令并合并 stderr。

    stdin 必须给 DEVNULL：nssm 某些子命令在没有控制台时会等输入，一直挂到超时。
    """
    try:
        proc = subprocess.run(
            args, capture_output=True, timeout=timeout,
            cwd=str(ROOT), stdin=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except FileNotFoundError:
        return -1, "找不到可执行文件"
    except PermissionError:
        return -1, "没有执行权限（可能被安全软件拦截）"
    except subprocess.TimeoutExpired:
        return -1, "命令超时"
    return proc.returncode, _decode((proc.stdout or b"") + (proc.stderr or b""))


# ------------------------------------------------------------------ nssm

def nssm_ok(path: Path = NSSM) -> bool:
    """只做静态校验：大小合理 + PE 头。

    不用 `nssm version` 探测——它会挂住；真正能不能跑，安装那步会立刻暴露。
    """
    try:
        if not path.exists() or path.stat().st_size < MIN_NSSM_BYTES:
            return False
        with open(path, "rb") as fh:
            return fh.read(2) == b"MZ"
    except OSError:
        return False


def download_nssm() -> Path | None:
    if nssm_ok():
        say(f"[ok] nssm 已就绪：{NSSM.name}（{NSSM.stat().st_size // 1024} KB）")
        return NSSM

    tmp_zip = ROOT / ".nssm_download.zip"
    for url in NSSM_SOURCES:
        say(f"[..] 下载 nssm：{url}")
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=120) as resp:
                data = resp.read()
            if len(data) < 50_000:
                say(f"     包过小（{len(data)} 字节），跳过")
                continue

            tmp_zip.write_bytes(data)
            with zipfile.ZipFile(tmp_zip) as zf:
                names = [n for n in zf.namelist() if n.lower().endswith("nssm.exe")]
                pick = next((n for n in names if "win64" in n.lower()), None) \
                    or (names[0] if names else None)
                if pick is None:
                    say("     包里没有 nssm.exe，跳过")
                    continue
                with zf.open(pick) as src, open(NSSM, "wb") as dst:
                    shutil.copyfileobj(src, dst)

            if nssm_ok():
                say(f"[ok] 已解压到 {NSSM}（{NSSM.stat().st_size // 1024} KB）")
                return NSSM
            say("     下载完成但文件校验不通过")
        except (urllib.error.URLError, TimeoutError) as exc:
            say(f"     网络不可用：{type(exc).__name__}")
        except (zipfile.BadZipFile, OSError) as exc:
            say(f"     处理失败：{exc}")
        finally:
            tmp_zip.unlink(missing_ok=True)

    say("[warn] 自动获取 nssm 失败。")
    say("       有代理的话先设置  set HTTPS_PROXY=...  再运行；")
    say("       或手工下载 https://nssm.cc/release/nssm-2.24.zip，")
    say(f"       把 win64\\nssm.exe 放到  {ROOT}")
    return None


# ------------------------------------------------------------------ 服务状态

def service_exists() -> bool:
    """用 nssm 查；查不了才退回 sc.exe。

    nssm status 对不存在的服务返回退出码 3 并输出 "Can't open service!"，
    对存在的服务返回 0 + SERVICE_RUNNING / SERVICE_STOPPED 之类。
    """
    if nssm_ok():
        code, out = run([str(NSSM), "status", SERVICE], timeout=15)
        low = out.lower()
        if "can't open service" in low or "does not exist" in low:
            return False
        return code == 0 and bool(out.strip())
    code, _ = run(["sc.exe", "query", SERVICE], timeout=15)
    return code == 0


def service_state() -> str:
    if not nssm_ok():
        return "未知"
    _, out = run([str(NSSM), "status", SERVICE], timeout=15)
    text = out.strip().replace("\x00", "")
    return text or "未知"


def port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def health_ok(port: int, token: str) -> tuple[bool, str]:
    url = f"http://127.0.0.1:{port}/api/v1/health"
    req = urllib.request.Request(url, headers={"X-Token": token} if token else {})
    try:
        with urllib.request.urlopen(req, timeout=4) as resp:
            return True, resp.read().decode("utf-8", "replace")[:160]
    except urllib.error.HTTPError as exc:
        return False, f"HTTP {exc.code}"
    except Exception as exc:
        return False, type(exc).__name__


# ------------------------------------------------------------------ 体检

def check(port: int) -> int:
    say("=== 安装前体检 ===")
    say(f"项目目录：{ROOT}")
    say(f"Python：  {sys.executable}")
    try:
        import numpy
        say(f"numpy：   {numpy.__version__}")
    except ImportError:
        return fail("当前 Python 没有 numpy，服务跑不起来。请改用 start.bat 自动挑选解释器。")

    say(f"管理员：  {'是' if is_admin() else '否（安装服务必须管理员，--check 不需要）'}")
    say(f"服务名：  {SERVICE}（{'已安装：' + service_state() if service_exists() else '未安装'}）")
    say(f"端口：    {port}（{'空闲' if port_free(port) else '被占用'}）")
    say(f"前端：    {'存在' if (ROOT / 'web' / 'index.html').exists() else '缺失！'}")
    say(f"数据：    {'存在' if (ROOT / 'data' / 'raw').exists() else '缺失'}")

    if nssm_ok():
        say(f"nssm：    就绪（{NSSM.stat().st_size // 1024} KB）")
    elif NSSM.exists():
        say(f"nssm：    文件异常（{NSSM.stat().st_size} 字节），安装时会重新下载")
    else:
        say("nssm：    未找到，安装时自动下载")
    return 0


# ------------------------------------------------------------------ 安装

def install(port: int, token: str) -> int:
    interp = sys.executable
    if not Path(interp).exists():
        return fail("定位不到当前解释器，请改用 start.bat。")

    say("=== 安装为 Windows 服务 ===")
    say(f"解释器：{interp}")
    say(f"端口：  {port}")
    say()

    nssm = download_nssm()
    if nssm is None:
        say()
        say("先用 run_forever.bat 顶着：不需要管理员、不需要 nssm，")
        say("窗口留着就在跑，关掉窗口才停。")
        return 2

    if service_exists():
        say("[..] 检测到旧服务，先停止并卸载（重装是常态，不该报错）")
        run([str(nssm), "stop", SERVICE], timeout=90)
        time.sleep(1)
        run([str(nssm), "remove", SERVICE, "confirm"], timeout=90)
        time.sleep(1)

    logs = ROOT / "logs"
    logs.mkdir(exist_ok=True)

    say("[..] 注册服务")
    code, out = run([str(nssm), "install", SERVICE, interp], timeout=60)
    if code != 0:
        return fail(f"注册失败（退出码 {code}）：{out.strip()[:300]}")

    # 参数必须逐个拆开传给 Python。原来写成一整串
    # "-m backend.server --port 8000" 时，Python 会把它当成单个参数直接报错。
    steps: list[tuple[str, list[str]]] = [
        ("工作目录", [str(nssm), "set", SERVICE, "AppDirectory", str(ROOT)]),
        ("启动参数", [str(nssm), "set", SERVICE, "AppParameters",
                  f"-m backend.server --port {port}"]),
        ("显示名", [str(nssm), "set", SERVICE, "DisplayName", DISPLAY]),
        ("描述", [str(nssm), "set", SERVICE, "Description",
                "Hand-drawn pattern stock screener (local research tool)"]),
        ("启动类型", [str(nssm), "set", SERVICE, "Start", "SERVICE_AUTO_START"]),
        ("崩溃重启", [str(nssm), "set", SERVICE, "AppExit", "Default", "Restart"]),
        ("重启间隔", [str(nssm), "set", SERVICE, "AppRestartDelay", "5000"]),
        ("启动节流", [str(nssm), "set", SERVICE, "AppThrottle", "10000"]),
        ("标准输出", [str(nssm), "set", SERVICE, "AppStdout", str(logs / "service.out.log")]),
        ("错误输出", [str(nssm), "set", SERVICE, "AppStderr", str(logs / "service.err.log")]),
        ("日志轮转", [str(nssm), "set", SERVICE, "AppRotateFiles", "1"]),
        ("在线轮转", [str(nssm), "set", SERVICE, "AppRotateOnline", "1"]),
        ("轮转阈值", [str(nssm), "set", SERVICE, "AppRotateBytes", "10485760"]),
    ]
    for label, cmd in steps:
        rc, msg = run(cmd, timeout=30)
        if rc != 0:
            say(f"[warn] 设置「{label}」返回 {rc}：{msg.strip()[:120]}")

    if token:
        run([str(nssm), "set", SERVICE, "AppEnvironmentExtra", f"APP_TOKEN={token}"], timeout=30)
        say("[ok] 已启用访问口令")
    else:
        say("[warn] 未设置 APP_TOKEN —— API 对本机任何程序开放。")
        say("       要对外访问请先设口令： set APP_TOKEN=你的密钥，再运行本脚本")

    say("[..] 启动服务")
    rc, msg = run([str(nssm), "start", SERVICE], timeout=120)
    if rc != 0:
        say(f"[warn] 启动命令返回 {rc}：{msg.strip()[:200]}")

    # 只认健康检查是不够的：如果 8000 上本来就有另一个实例，
    # 它会把健康检查答得漂漂亮亮，而服务其实因为端口冲突在反复崩溃。
    # 所以必须同时确认"服务自身状态是 RUNNING"。
    say("[..] 等待就绪")
    ok, detail, state = False, "", ""
    for _ in range(30):
        state = service_state()
        ok, detail = health_ok(port, token)
        if ok and "RUNNING" in state.upper():
            break
        time.sleep(1)

    say()
    if ok and "RUNNING" in state.upper():
        say(f"[成功] 服务已运行：http://127.0.0.1:{port}")
        say("       开机自启、崩溃 5 秒后自动拉起、注销也不停。")
        say(f"       健康检查：{detail}")
        say()
        say(f"日志：{logs / 'app.log'}")
        say("卸载：uninstall_service.bat")
        return 0

    say("[失败] 服务没有正常起来。")
    say(f"       服务状态：{state or '未知'}")
    if ok:
        say(f"       注意：端口 {port} 有响应，但服务自己不是 RUNNING，")
        say("       很可能是别的进程占着这个端口，健康检查是它在应答。")
    err_log = logs / "service.err.log"
    if err_log.exists() and err_log.stat().st_size:
        tail = err_log.read_text(encoding="utf-8", errors="replace").strip().splitlines()[-8:]
        say("       错误日志末尾：")
        for line in tail:
            say(f"         {line}")
    say(f"       健康检查结果：{detail}")
    say("       常见原因：端口被占用、numpy 缺失、路径含中文。")
    return 3


def remove() -> int:
    if not service_exists():
        say("[ok] 服务本就没安装，无需卸载。")
        return 0

    if nssm_ok():
        say(f"[..] 停止 {SERVICE}")
        run([str(NSSM), "stop", SERVICE], timeout=120)
        time.sleep(1)
        say(f"[..] 卸载 {SERVICE}")
        code, out = run([str(NSSM), "remove", SERVICE, "confirm"], timeout=120)
    else:
        say("[warn] nssm 不可用，改用 sc.exe")
        run(["sc.exe", "stop", SERVICE], timeout=120)
        code, out = run(["sc.exe", "delete", SERVICE], timeout=120)

    if code != 0 and service_exists():
        return fail(f"卸载失败：{out.strip()[:200]}")
    say("[成功] 服务已卸载。data\\ 与 logs\\ 均未删除。")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("port", nargs="?", default=None, help="监听端口，默认 8000")
    parser.add_argument("--check", action="store_true", help="只体检，不改动系统")
    parser.add_argument("--remove", action="store_true", help="停止并卸载服务")
    parser.add_argument("--force", action="store_true", help="端口被占用时仍强行安装")
    args = parser.parse_args()

    port = int(args.port or os.getenv("PORT") or 8000)
    token = os.getenv("APP_TOKEN", "").strip()

    if args.remove:
        if not is_admin():
            return fail("卸载服务需要管理员权限。请右键「以管理员身份运行」。")
        return remove()

    if args.check:
        return check(port)

    if not is_admin():
        say("[失败] 需要管理员权限。")
        say("       右键 install_service.bat →「以管理员身份运行」")
        say("       或者用 run_forever.bat（不需要管理员，但窗口要留着）")
        return 1

    if not (ROOT / "web" / "index.html").exists():
        return fail(f"前端目录缺失：{ROOT / 'web'}")

    # 端口被别人占着时不能装：服务会绑不上端口反复崩溃，
    # 而健康检查会被那个占用者应答，看着像成功，实际什么都没跑起来。
    # 已经装过服务的情况除外——脚本会先停掉旧服务，端口自然释放。
    if not port_free(port) and not service_exists() and not args.force:
        say(f"[失败] 端口 {port} 已被占用，可能是你手动起的旧实例。")
        say("       先把它关掉：关掉那个命令行窗口，或执行")
        say(f"         netstat -ano | findstr :{port}      rem 记住最后的 PID")
        say(f"         taskkill /PID <PID> /F")
        say()
        say("       确认要强行安装（服务会反复重启）就加 --force。")
        return 1

    return install(port, token)


if __name__ == "__main__":
    sys.exit(main())
