"""HTTP 入口：标准库实现，只依赖 numpy。

为什么不用 FastAPI：这个环境里 pip 的索引不可用（手动下载十几个 wheel 才能装完
pydantic/starlette/anyio 那一串），而本场景是低并发单机工具，标准库完全够用。
换框架只需重写这层薄壳，业务逻辑都在 service.py 里，一行都不用动。

启动：
    python -m backend.server --port 8000
"""
from __future__ import annotations

import argparse
import hmac
import json
import logging
import mimetypes
import os
import posixpath
import signal
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from .data.store import Store
from .runlog import setup as log_setup
from .service import MatchService, ServiceError

# 电脑上是项目里的 web/；手机上由 APP_WEB_DIR 指向打进 APK 的那份前端资源
WEB_DIR = Path(os.getenv("APP_WEB_DIR") or (Path(__file__).resolve().parents[1] / "web")).resolve()
log = logging.getLogger("http")

# 访问口令。设了才启用，不设就完全开放（本机自用）。对外提供服务必须设。
APP_TOKEN = os.getenv("APP_TOKEN", "").strip()

# 同时在处理的请求上限。ThreadingHTTPServer 默认每个请求开一个线程，
# 被扫或者被压测时会瞬间开出几百个，内存直接顶满。
MAX_CONCURRENCY = int(os.getenv("MAX_CONCURRENCY", "32"))
_SLOTS = threading.BoundedSemaphore(MAX_CONCURRENCY)

_EXTRA_MIME = {
    ".js": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".html": "text/html; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
}


class Server(ThreadingHTTPServer):
    """listen backlog 要在 bind/listen 之前生效，构造后再赋值是无效的，
    所以必须在类上声明。默认的 5 并发一上来连接就在 TCP 层被拒，
    用户看到"连不上"而不是明确的 503。
    """
    request_queue_size = 128
    daemon_threads = True


def build_handler(service: MatchService):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        # 慢连接不能一直占着线程，30 秒无进展就断开
        timeout = 30

        # ---------------------------------------------- 工具

        def _enter(self, route: str) -> bool:
            """并发闸门 + 口令校验。返回 False 表示已回过响应，调用方直接收工。"""
            if not _SLOTS.acquire(blocking=False):
                self._send_json(503, {"code": "BUSY", "message": "服务繁忙，请稍后重试"})
                return False
            self._holding = True
            if route.startswith("/api/") and not self._authorized():
                self._leave()
                self._send_json(401, {"code": "UNAUTHORIZED", "message": "需要访问口令"})
                return False
            return True

        def _leave(self) -> None:
            if getattr(self, "_holding", False):
                self._holding = False
                _SLOTS.release()

        def _authorized(self) -> bool:
            if not APP_TOKEN:
                return True
            given = self.headers.get("X-Token") or ""
            if not given:
                qs = parse_qs(urlparse(self.path).query)
                given = (qs.get("token") or [""])[0]
            # 定时比较，避免按字节比较泄漏口令长度信息
            return hmac.compare_digest(given, APP_TOKEN)

        def _send_json(self, status: int, payload: dict) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _send_file(self, path: Path) -> None:
            if not path.is_file():
                self._send_json(404, {"code": "NOT_FOUND", "message": "文件不存在"})
                return
            data = path.read_bytes()
            mime = _EXTRA_MIME.get(path.suffix.lower()) or mimetypes.guess_type(path.name)[0] \
                or "application/octet-stream"
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(data)))
            # 前端是零构建直接改文件，浏览器缓存会让改动看不见，这里禁用缓存
            self.send_header("Cache-Control", "no-cache, must-revalidate")
            self.end_headers()
            self.wfile.write(data)

        def _fail(self, exc: ServiceError) -> None:
            self._send_json(exc.status, {"code": exc.code, "message": exc.message})

        # ---------------------------------------------- 路由

        def do_GET(self) -> None:
            route = urlparse(self.path).path
            if not self._enter(route):
                return
            try:
                if route == "/":
                    self._send_file(WEB_DIR / "index.html")
                elif route == "/api/v1/health":
                    self._send_json(200, service.health())
                elif route == "/api/v1/meta":
                    self._send_json(200, service.meta())
                elif route == "/api/v1/update/status":
                    self._send_json(200, service.update_status())
                elif route == "/api/v1/sources":
                    self._send_json(200, service.sources())
                elif route.startswith("/api/v1/stock/"):
                    self._serve_stock(route)
                elif route.startswith("/static/"):
                    self._serve_static(route)
                else:
                    self._send_json(404, {"code": "NOT_FOUND", "message": f"无此路由 {route}"})
            except ServiceError as exc:
                self._fail(exc)
            except Exception as exc:
                log.exception("GET %s 处理异常", route)
                self._send_json(500, {"code": "INTERNAL", "message": str(exc)})
            finally:
                self._leave()

        def _serve_stock(self, route: str) -> None:
            code = unquote(route[len("/api/v1/stock/"):]).strip("/")
            if not code:
                self._send_json(400, {"code": "BAD_CODE", "message": "缺少股票代码"})
                return

            qs = parse_qs(urlparse(self.path).query)
            period = (qs.get("period") or ["daily"])[0]

            def _int(name: str, default: int) -> int:
                try:
                    return int((qs.get(name) or [str(default)])[0])
                except ValueError:
                    return default

            limit = _int("limit", 160)
            start = (qs.get("start") or [""])[0].strip() or None
            end = (qs.get("end") or [""])[0].strip() or None
            pad = _int("pad", 0)

            try:
                self._send_json(200, service.stock_detail(
                    code, period, min(max(limit, 20), 600), start, end, pad))
            except ServiceError as exc:
                self._fail(exc)

        def _serve_static(self, route: str) -> None:
            rel = posixpath.normpath(unquote(route[len("/static/"):]))
            # 防目录穿越：解析后必须仍在 web 目录内
            target = (WEB_DIR / rel).resolve()
            if not str(target).startswith(str(WEB_DIR)):
                self._send_json(403, {"code": "FORBIDDEN", "message": "越权访问"})
                return
            self._send_file(target)

        def do_POST(self) -> None:
            route = urlparse(self.path).path
            if not self._enter(route):
                return
            try:
                if route == "/api/v1/update":
                    # 必须先把请求体读掉再返回。
                    # 不读的话，Content-Length 声明的字节会留在连接里，
                    # 被 HTTP 解析器当成下一个请求的起始行，日志里就会出现
                    # 「Bad request syntax ('{}')」——而且下一次请求可能直接错位。
                    try:
                        n = int(self.headers.get("Content-Length") or 0)
                        if n > 0:
                            self.rfile.read(n)
                    except (ValueError, OSError):
                        pass
                    # 手动触发更新。立刻返回，进度由 /api/v1/update/status 轮询。
                    try:
                        self._send_json(200, service.update_now())
                    except ServiceError as exc:
                        self._fail(exc)
                    return

                if route != "/api/v1/pattern/match":
                    self._send_json(404, {"code": "NOT_FOUND", "message": f"无此路由 {route}"})
                    return

                try:
                    length = int(self.headers.get("Content-Length") or 0)
                    raw = self.rfile.read(length) if length else b"{}"
                    payload = json.loads(raw.decode("utf-8"))
                except (ValueError, UnicodeDecodeError) as exc:
                    self._send_json(400, {"code": "BAD_JSON", "message": f"请求体不是合法 JSON：{exc}"})
                    return

                try:
                    self._send_json(200, service.match(payload))
                except ServiceError as exc:
                    self._fail(exc)
                except Exception as exc:
                    # 兜底：任何未预期异常都要有响应，不能让前端干等
                    log.exception("POST %s 处理异常", route)
                    self._send_json(500, {"code": "INTERNAL", "message": str(exc)})
            finally:
                self._leave()

        def log_message(self, fmt: str, *args) -> None:
            # 只记关键请求，健康检查轮询会刷屏
            if "/health" in (self.path or ""):
                return
            log.info("%s %s", self.address_string(), fmt % args)

    return Handler


def main() -> None:
    parser = argparse.ArgumentParser(description="手绘形态选股服务")
    parser.add_argument("--port", type=int, default=int(os.getenv("PORT", "8000")))
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--top", type=int, default=int(os.getenv("UNIVERSE_SIZE", "0")),
                        help="股票池大小，0 表示全市场")
    parser.add_argument("--open", action="store_true", help="启动后自动打开浏览器")
    args = parser.parse_args()

    log_setup()
    log.info("启动：port=%s host=%s top=%s cwd=%s", args.port, args.host, args.top, os.getcwd())

    if not WEB_DIR.exists():
        raise SystemExit(f"[boot] 前端目录不存在：{WEB_DIR}")

    store = Store(top_n=args.top)
    service = MatchService(store)

    def load() -> None:
        try:
            service.boot_up()                 # 只读本地缓存，秒级
            # 日更、补数据、每日定时都由这一个串行编排管，
            # 不能让它们各开线程——那会同时抢同一批免费接口
            service.start_background_work()
        except Exception:
            service.boot = {"state": "error", "message": "启动装载失败，详见 logs/app.log"}
            log.exception("启动装载失败")

    # 先让端口监听，再后台装数据。
    # 否则装载那几十秒里浏览器连不上，看着就像"服务起不来"。
    threading.Thread(target=load, daemon=True).start()

    try:
        httpd = Server((args.host, args.port), build_handler(service))
    except OSError as exc:
        log.error("端口 %s 起不来：%s", args.port, exc)
        print(f"[boot] 端口 {args.port} 起不来，可能已被占用；换端口：start.bat 8010", flush=True)
        raise SystemExit(1)

    url = f"http://{args.host}:{args.port}"
    log.info("服务已监听 %s（并发上限 %s，鉴权 %s）",
             url, MAX_CONCURRENCY, "开启" if APP_TOKEN else "关闭")
    print(f"[boot] 服务已监听 {url}", flush=True)

    # 收到停止信号时先停后台线程，再退出。
    # 不处理的话后台可能正写到一半缓存文件——虽然现在是原子写，
    # 但一个干净的退出日志在排查"服务怎么忽然没了"时很值钱。
    def _stop(signum, _frame) -> None:
        log.info("收到信号 %s，准备退出", signum)
        store.stop_sync()
        threading.Thread(target=httpd.shutdown, daemon=True).start()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, _stop)
        except (ValueError, OSError):
            pass       # 某些环境下主线程受限，退化为默认行为

    if args.open:
        threading.Timer(1.2, lambda: webbrowser.open(url)).start()

    try:
        httpd.serve_forever()
    finally:
        httpd.server_close()
        log.info("服务已停止")
        print("[boot] 已停止", flush=True)


if __name__ == "__main__":
    main()
