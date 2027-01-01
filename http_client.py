# -*- coding: utf-8 -*-
"""公共 HTTP 层：Session 工厂、UA 池、有限重试、随机限速与错误分类。"""
import random
import time

import requests


UA_POOL = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
)

RETRYABLE_STATUS = {500, 502, 503, 504}


class ErrorKind:
    OK = "ok"
    AUTH = "auth"
    RATE_LIMIT = "rate_limit"
    NETWORK = "network"
    SERVER = "server"
    CLIENT = "client"
    PARSE = "parse"
    UNKNOWN = "unknown"


def pick_ua():
    return random.choice(UA_POOL)


def parse_cookie_str(cookie_str):
    cookies = {}
    if not cookie_str:
        return cookies
    for part in cookie_str.split(";"):
        part = part.strip()
        if "=" in part:
            k, v = part.split("=", 1)
            k = k.strip()
            if k:
                cookies[k] = v.strip()
    return cookies


def build_session(cookie_str=None, headers=None, ua=None):
    """构建带默认 UA、Accept-Language 与 Cookie 的 requests.Session。"""
    s = requests.Session()
    s.headers.update({
        "User-Agent": ua or pick_ua(),
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    })
    if headers:
        s.headers.update(headers)
    if cookie_str:
        for k, v in parse_cookie_str(cookie_str).items():
            s.cookies.set(k, v)
    return s


def classify_exception(exc):
    if isinstance(exc, (requests.exceptions.Timeout,
                        requests.exceptions.ConnectionError)):
        return ErrorKind.NETWORK
    if isinstance(exc, ValueError):
        return ErrorKind.PARSE
    return ErrorKind.UNKNOWN


def classify_status(code):
    if 200 <= code < 300:
        return ErrorKind.OK
    if code in (401, 302, 301):
        return ErrorKind.AUTH
    if code in (403, 429):
        return ErrorKind.RATE_LIMIT
    if code in RETRYABLE_STATUS or code >= 500:
        return ErrorKind.SERVER
    if 400 <= code < 500:
        return ErrorKind.CLIENT
    return ErrorKind.UNKNOWN


def request_with_retry(session, method, url, retries=2, backoff=1.5,
                       timeout=15, **kwargs):
    """仅对连接失败、超时和 5xx 执行有限退避重试；4xx/302 不重试。"""
    last_exc = None
    for attempt in range(retries + 1):
        try:
            resp = session.request(method, url, timeout=timeout, **kwargs)
            if resp.status_code in RETRYABLE_STATUS and attempt < retries:
                time.sleep(backoff * (2 ** attempt) + random.uniform(0.1, 0.5))
                continue
            return resp
        except (requests.exceptions.ConnectionError,
                requests.exceptions.Timeout) as exc:
            last_exc = exc
            if attempt < retries:
                time.sleep(backoff * (2 ** attempt) + random.uniform(0.2, 0.8))
                continue
            raise
    if last_exc:
        raise last_exc
    raise RuntimeError("request_with_retry exhausted unexpectedly")


class RateLimiter:
    """简单的随机间隔限速器。"""

    def __init__(self, min_delay=1.5, max_delay=3.5):
        self.min_delay = max(0.0, float(min_delay))
        self.max_delay = max(self.min_delay, float(max_delay))
        self._last_ts = 0.0

    def wait(self):
        now = time.monotonic()
        if self._last_ts > 0:
            target = random.uniform(self.min_delay, self.max_delay)
            elapsed = now - self._last_ts
            if elapsed < target:
                time.sleep(target - elapsed)
        self._last_ts = time.monotonic()
