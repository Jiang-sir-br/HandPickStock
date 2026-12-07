"""日志：落盘 + 按大小轮转 + 同时打到控制台。

长期运行的服务，日志是唯一的事后证据。只在控制台打日志，等于没有——
用户关掉窗口或者用服务方式跑起来，stdout 就没人接了。
"""
from __future__ import annotations

import logging
import os
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

# 手机上日志必须落在 app 私有目录，否则写不进去、还会导致启动失败
ROOT = Path(os.getenv("APP_DATA_DIR") or Path(__file__).resolve().parents[1])
LOG_DIR = ROOT / "logs"

_FMT = logging.Formatter("[%(asctime)s] %(levelname)-5s %(name)s: %(message)s",
                         "%Y-%m-%d %H:%M:%S")


def setup(level: int = logging.INFO) -> None:
    root = logging.getLogger()
    if root.handlers:          # 重复调用（测试里）不要挂两个 handler
        return
    root.setLevel(level)

    LOG_DIR.mkdir(parents=True, exist_ok=True)
    # 10MB × 5 个文件封顶，一个月也就 60MB，不会把磁盘写满
    fh = RotatingFileHandler(LOG_DIR / "app.log", maxBytes=10 * 1024 * 1024,
                             backupCount=5, encoding="utf-8")
    fh.setFormatter(_FMT)
    root.addHandler(fh)

    # Windows 控制台默认 GBK，中文日志容易抛 UnicodeEncodeError，宁可替换掉也不要中断
    stream = sys.stdout
    if hasattr(stream, "reconfigure"):
        try:
            stream.reconfigure(errors="replace")
        except Exception:
            pass
    sh = logging.StreamHandler(stream)
    sh.setFormatter(_FMT)
    root.addHandler(sh)


def get(name: str) -> logging.Logger:
    return logging.getLogger(name)
