#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""net — fundkit 唯一 HTTP 出口：显式超时 / 有限重试 / 可判定降级

约束（2026-12 网络健壮性改造）
------------------------------
1. 所有请求必须有显式超时，绝不无限等待：
   connect 默认 5s、read 默认 20s，均可用环境变量覆盖
   （``FUND_SPACE_HTTP_CONNECT_TIMEOUT`` / ``FUND_SPACE_HTTP_READ_TIMEOUT``）。
   urllib 只有单一 socket 超时，这里打开连接用 connect，拿到响应后
   把底层 socket 切到 read，从而把两段分开。
2. 只有网络类错误才重试，HTTP 4xx 不重试；退避为指数
   （``backoff * 2**i``，默认 0.5s / 1s）。重试次数默认 2
   （``FUND_SPACE_HTTP_RETRIES``），可用 ``FUND_SPACE_HTTP_BACKOFF`` 调基值。
3. 失败统一抛 :class:`HttpError`，消息里带 分类 / 尝试次数 / 超时值，
   上层原样写进 degraded，不吞不留白。
4. 模块导入时设置一个较大的 socket 默认超时作为**兜底**（默认 45s，
   ``FUND_SPACE_SOCKET_TIMEOUT`` 可调）。第 1~3 条不依赖它。
"""

from __future__ import annotations

import os
import socket
import ssl
import time
import urllib.error
import urllib.request

DEFAULTS = {"connect": 5.0, "read": 20.0, "retries": 2, "backoff": 0.5}

# 这些状态码通常是瞬时故障，值得重试；4xx 一律不重试。
RETRY_STATUS = (408, 425, 429, 500, 502, 503, 504)

_ctx = ssl.create_default_context()


def config():
    """读取超时/重试配置（每次调用现读，便于测试与运行期调整）。"""
    def _float(name, default, minimum):
        try:
            value = float(os.environ.get(name, default))
        except (TypeError, ValueError):
            return default
        return value if value >= minimum else default

    def _int(name, default):
        try:
            value = int(os.environ.get(name, default))
        except (TypeError, ValueError):
            return default
        return value if value >= 0 else default

    return {
        "connect": _float("FUND_SPACE_HTTP_CONNECT_TIMEOUT", DEFAULTS["connect"], 0.1),
        "read": _float("FUND_SPACE_HTTP_READ_TIMEOUT", DEFAULTS["read"], 0.1),
        "retries": _int("FUND_SPACE_HTTP_RETRIES", DEFAULTS["retries"]),
        "backoff": _float("FUND_SPACE_HTTP_BACKOFF", DEFAULTS["backoff"], 0.0),
    }


def classify(exc):
    """把异常归成可读分类：timeout / connection / http / ssl / other。"""
    if isinstance(exc, (socket.timeout, TimeoutError)):
        return "timeout"
    if isinstance(exc, urllib.error.HTTPError):
        return "http"
    if isinstance(exc, urllib.error.URLError):
        reason = getattr(exc, "reason", None)
        if isinstance(reason, (socket.timeout, TimeoutError)):
            return "timeout"
        return "connection"
    if isinstance(exc, ssl.SSLError):
        return "ssl"
    if isinstance(exc, (ConnectionError, OSError)):
        return "connection"
    return "other"


class HttpError(RuntimeError):
    """取数失败的统一异常；消息可直接写进 degraded。"""

    def __init__(self, url, kind, attempts, last, connect_timeout, read_timeout):
        self.url = url
        self.kind = kind
        self.attempts = attempts
        self.last = last
        self.connect_timeout = connect_timeout
        self.read_timeout = read_timeout
        detail = str(last) or last.__class__.__name__
        super().__init__(
            f"{kind}：{attempts} 次尝试均失败"
            f"（connect {connect_timeout:g}s / read {read_timeout:g}s）"
            f" — {detail[:160]}")


def _set_read_timeout(resp, seconds):
    """把已建立的响应 socket 切到读取超时。

    urllib 只支持一个总超时；底层 socket 通常可以从
    ``resp.fp.raw._sock`` 取到。取不到（自定义 handler / 已包装流）时
    不报错，退回 connect 超时——绝不因此让请求失败。
    """
    sock = None
    try:
        raw = getattr(getattr(resp, "fp", None), "raw", None)
        sock = getattr(raw, "_sock", None) or getattr(raw, "socket", None)
    except Exception:
        sock = None
    if sock is not None and hasattr(sock, "settimeout"):
        try:
            sock.settimeout(seconds)
            return True
        except OSError:
            return False
    return False


def fetch_text(url, headers=None, timeout=None, retries=None, encoding="utf-8",
               context=None, retry_status=RETRY_STATUS):
    """GET 一个 URL，返回解码后的文本。

    timeout   覆盖 **read** 超时（兼容旧调用方把 timeout=25 当“总等待”的语义）；
              connect 仍用配置值，确保连接阶段也有界。
    retries   额外重试次数；缺省读配置（默认 2，即最多 3 次尝试）。
    失败抛 :class:`HttpError`；消息含分类与尝试次数。
    """
    cfg = config()
    connect_t = cfg["connect"]
    read_t = float(timeout) if timeout is not None else cfg["read"]
    extra = cfg["retries"] if retries is None else max(0, int(retries))
    attempts = extra + 1
    last = None
    kind = "other"

    for i in range(attempts):
        try:
            req = urllib.request.Request(url, headers=dict(headers or {}))
            with urllib.request.urlopen(req, context=context or _ctx,
                                        timeout=connect_t) as resp:
                _set_read_timeout(resp, read_t)
                raw = resp.read()
            return raw.decode(encoding, errors="replace")
        except urllib.error.HTTPError as e:
            last = e
            kind = "http"
            if e.code not in retry_status:
                raise HttpError(url, kind, i + 1, e, connect_t, read_t) from e
        except Exception as e:                    # noqa: BLE001 —— 统一归类后上抛
            last = e
            kind = classify(e)
        if i < attempts - 1:
            time.sleep(cfg["backoff"] * (2 ** i))

    raise HttpError(url, kind, attempts, last, connect_t, read_t) from last


def install_socket_backstop(seconds=None):
    """进程级兜底：未显式设超时的 socket 也不会永远挂住。"""
    try:
        value = float(seconds if seconds is not None
                      else os.environ.get("FUND_SPACE_SOCKET_TIMEOUT", "45"))
    except (TypeError, ValueError):
        return
    if value > 0:
        socket.setdefaulttimeout(value)


install_socket_backstop()
