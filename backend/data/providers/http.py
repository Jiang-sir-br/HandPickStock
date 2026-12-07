"""HTTP 小工具：所有源共用的取数与错误分类。

单独成文件的原因：每个源都要一套「带 UA、带 Referer、重试、把异常翻译成
ProviderError」的逻辑。分散写五份，改超时策略就得改五个地方。
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

from .base import ProviderError, is_hard_failure

_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")

# 默认直连，不走系统代理。
#
# 这不是想当然：开发机上有 https_proxy=http://127.0.0.1:xxxxx 时，
# urllib 会把所有请求塞进代理，而代理对 tencent/xueqiu/eastmoney 这些域名
# 经常返回 "Tunnel connection failed: 502"，表现就是「三个源同时挂」，
# 非常像接口被封，其实是本地代理不支持 CONNECT。实测绕过代理后腾讯立刻恢复。
#
# A 股行情接口的服务器都在国内，直连本来就更快。需要在海外用代理的话，
# 设 APP_HTTP_PROXY=http://host:port 即可，仍然留着这条路。
_PROXY = os.getenv("APP_HTTP_PROXY", "").strip()

_opener: urllib.request.OpenerDirector | None = None


def _get_opener() -> urllib.request.OpenerDirector:
    global _opener
    if _opener is not None:
        return _opener
    handlers: list = []
    if _PROXY:
        handlers.append(urllib.request.ProxyHandler(
            {"http": _PROXY, "https": _PROXY}))
    else:
        # 空 dict = 明确禁用代理，包括环境变量里配的那些
        handlers.append(urllib.request.ProxyHandler({}))
    _opener = urllib.request.build_opener(*handlers)
    return _opener


def build(url: str, params: dict | None = None) -> str:
    return f"{url}?{urllib.parse.urlencode(params)}" if params else url


def get_text(url: str, *, headers: dict | None = None, retries: int = 1,
             timeout: int = 10, encoding: str = "utf-8") -> str:
    """取文本。

    retries 默认 1（不重试）是有意的：跨源降级已经把「这个源不行」这件事
    处理掉了，单个源内部再重试 2 次，一次失败就要白等 20+ 秒。
    批量更新 1000 只时，这点延迟会累积成十几分钟。
    """
    hdrs = {"User-Agent": _UA, "Accept": "*/*"}
    if headers:
        hdrs.update(headers)

    op = _get_opener()
    last: Exception | None = None
    for attempt in range(max(1, retries)):
        try:
            req = urllib.request.Request(url, headers=hdrs)
            with op.open(req, timeout=timeout) as resp:
                return resp.read().decode(encoding, errors="replace")
        except Exception as exc:
            last = exc
            if attempt + 1 < max(1, retries):
                time.sleep(0.8 * (attempt + 1))

    assert last is not None
    raise ProviderError(f"请求失败 {_short(url)}: {type(last).__name__}: {last}",
                        hard=is_hard_failure(last))


def get_json(url: str, params: dict | None = None, **kwargs) -> dict:
    text = get_text(build(url, params), **kwargs)
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        # 免费接口在限流时常常返回 HTML 错误页而不是 JSON，
        # 这里必须归为源级故障，否则会被当成「这只票没数据」
        raise ProviderError(f"返回非 JSON: {text[:120]!r}", hard=True) from exc


def get_jsonp(url: str, params: dict | None = None, **kwargs):
    """剥掉 JSONP 外壳（同花顺用 quotebridge_xxx({...}) 包着）。"""
    text = get_text(build(url, params), **kwargs)
    start = text.find("(")
    end = text.rfind(")")
    if start < 0 or end <= start:
        raise ProviderError(f"非 JSONP 响应: {text[:120]!r}", hard=True)
    body = text[start + 1:end]
    try:
        return json.loads(body)
    except json.JSONDecodeError as exc:
        raise ProviderError(f"JSONP 解析失败: {body[:120]!r}", hard=True) from exc


def _short(url: str) -> str:
    """错误信息里只留域名和路径，参数一长把日志刷得没法看。"""
    try:
        parts = urllib.parse.urlsplit(url)
        return f"{parts.netloc}{parts.path}"
    except Exception:
        return url[:60]
