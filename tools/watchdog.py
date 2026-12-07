"""进程守护：服务异常退出就自动拉起。

为什么不只靠 Windows 服务：注册系统服务需要管理员权限，而且出问题时排查链路长。
这个脚本用普通用户权限就能跑，适合"开机后挂着不管"的场景。

连续崩溃保护：5 分钟内崩 5 次就停下，把日志留给人工看。
不带这个保护，一个启动即崩的 bug 会变成每 5 秒重启一次的死循环，
把磁盘写满、CPU 跑满，而且真出问题时日志被刷得根本看不清。

用法：
    python -m tools.watchdog          # 默认 8000
    python -m tools.watchdog 8010
"""
from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

MAX_CRASH = 5          # 窗口内允许的崩溃次数
WINDOW = 300           # 秒
RETRY_DELAY = 5.0

_stop = False
_child: subprocess.Popen | None = None


def _on_signal(signum, _frame) -> None:
    global _stop
    _stop = True
    print(f"[watchdog] 收到信号 {signum}，正在停止…", flush=True)
    if _child and _child.poll() is None:
        _child.terminate()
        try:
            _child.wait(timeout=10)
        except subprocess.TimeoutExpired:
            _child.kill()


def main() -> int:
    global _child
    port = sys.argv[1] if len(sys.argv) > 1 else "8000"
    cmd = [sys.executable, "-m", "backend.server", "--port", port]

    import signal
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, _on_signal)
        except (ValueError, OSError):
            pass

    crashes: list[float] = []
    print(f"[watchdog] 启动 {sys.executable} -m backend.server --port {port}", flush=True)

    while not _stop:
        _child = subprocess.Popen(cmd, cwd=str(ROOT))
        code = _child.wait()

        if _stop:
            break

        now = time.time()
        crashes = [t for t in crashes if now - t < WINDOW] + [now]
        if len(crashes) > MAX_CRASH:
            print(f"[watchdog] {WINDOW} 秒内已崩溃 {len(crashes) - 1} 次，停止重启。"
                  f"请查看 logs/app.log 定位原因。", flush=True)
            return 1

        print(f"[watchdog] 服务退出（code={code}），{RETRY_DELAY:.0f}s 后重启", flush=True)
        time.sleep(RETRY_DELAY)

    print("[watchdog] 已退出", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
