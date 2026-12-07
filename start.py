"""启动入口：环境检查、端口检测、友好提示全在这里。

为什么不在 .bat 里写这些：cmd 对 UTF-8 编码的批处理解析极不可靠，中文字节会被
当成双字节字符吃掉引号和换行，整个脚本会错位成"命令不存在"。
所以 .bat 只保留几行纯 ASCII 用来找到 python，其余交给这个文件。

用法：
    python start.py                 # 默认 8000 端口，对局域网开放（手机要用）
    python start.py 8010            # 指定端口
    python start.py 8010 127.0.0.1  # 只允许本机访问
"""
from __future__ import annotations

import os
import socket
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def port_in_use(port: int, host: str = "127.0.0.1") -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.6)
        return s.connect_ex((host, port)) == 0


def lan_ip() -> str:
    """拿本机在局域网里的地址。

    连一个外部地址只是为了问系统"默认走哪块网卡"，不会真的发包；
    比解析 ipconfig 稳，也不用处理 GBK 输出。
    """
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def main() -> int:
    port = 8000
    host = os.getenv("BIND_HOST", "0.0.0.0")
    if len(sys.argv) > 1:
        try:
            port = int(sys.argv[1])
        except ValueError:
            print(f"[错误] 端口必须是数字，收到的是：{sys.argv[1]}")
            return 1
    if len(sys.argv) > 2:
        host = sys.argv[2]

    print("=" * 44)
    print("    手绘形态选股")
    print("=" * 44)
    print()
    print(f"[1/4] python   {sys.version.split()[0]}")

    try:
        import numpy
    except ImportError:
        print()
        print("[错误] 缺少 numpy —— 这个项目只依赖它一个")
        print()
        print("  装一下：")
        print(f"      {sys.executable} -m pip install -r requirements.txt")
        print()
        print("  pip 若连不上索引，用离线 wheel：")
        print(f"      {sys.executable} -m pip install --no-index --no-deps "
              f".wheels/numpy-2.5.5-cp313-cp313-win_amd64.whl")
        return 1
    print(f"[2/4] numpy    {numpy.__version__}")

    if not (ROOT / "backend" / "server.py").exists():
        print()
        print(f"[错误] 找不到 backend/server.py，当前目录：{ROOT}")
        print("  请把 start.py 放在项目根目录下运行")
        return 1
    print("[3/4] 项目目录 OK")

    if port_in_use(port):
        print(f"[4/4] 端口 {port} 已被占用")
        print()
        print(f"  很可能服务已经在跑了，直接用浏览器打开：")
        print(f"      http://127.0.0.1:{port}")
        print()
        print(f"  要换端口启动：")
        print(f"      start.bat 8010")
        return 0
    print(f"[4/4] 端口     {port} 可用")

    print()
    print("-" * 44)
    print("  电脑上打开：")
    print(f"      http://127.0.0.1:{port}")
    if host == "0.0.0.0":
        ip = lan_ip()
        print()
        print("  手机上填这个地址（同一 Wi-Fi）：")
        print(f"      {ip}:{port}")
        print("  首次启动 Windows 会弹防火墙提示，要勾「专用网络」并允许。")
    print()
    print("  数据在后台装载，页面顶部会显示进度")
    print("  关掉这个窗口（或按 Ctrl+C）即停止服务")
    print("-" * 44)
    print()

    sys.argv = ["backend.server", "--port", str(port), "--host", host, "--open"]
    from backend.server import main as server_main

    try:
        server_main()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
