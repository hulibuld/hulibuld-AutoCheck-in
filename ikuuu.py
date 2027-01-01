# -*- coding: utf-8 -*-
"""ikuuu（SSPanel-UIM）每日自动签到：Cookie 模式 + 惰性多域名探测与故障回退。
使用 macOS 系统自带 /usr/bin/curl（HTTP/2 + 直连），避免 Cloudflare/TLS 对 Python urllib3 的 EOF 断连。
不调用 /auth/login（该接口强制极验验证）。
"""
import json
import subprocess
import time

import http_client

DEFAULT_DOMAINS = (
    "ikuuu.top",
    "ikuuu.one",
    "ikuuu.pw",
    "ikuuu.me",
    "ikuuu.dev",
    "ikuuu.fyi",
)

# curl 瞬断/网络类可重试退出码（DNS/连接/超时/TLS握手/空响应/接收中断）
RETRYABLE_CURL_CODES = {6, 7, 28, 35, 52, 56}

AUTH_HINTS = ("/auth/login", "auth/login")
ANNOUNCE_HINTS = ("最新域名", "永久地址", "最新地址")
USER_PAGE_HINTS = ("/user/checkin", "checkin", "签到", "退出登录", "logout")


def _clean_domain(dom):
    return (dom or "").replace("https://", "").replace("http://", "").strip("/")


def _ordered_domains(domains=None, preferred=None):
    raw = ([preferred] if preferred else []) + list(domains or DEFAULT_DOMAINS)
    out = []
    seen = set()
    for d in raw:
        dc = _clean_domain(d)
        if dc and dc not in seen:
            seen.add(dc)
            out.append(dc)
    return out


def _build_attempts(cookie_str, domains=None, preferred=None, candidates=None):
    """非惰性回退模式：构造待尝试的 (domain, cookie_str, source) 列表。"""
    attempts = []
    seen = set()

    for item in (candidates or []):
        dom = _clean_domain(item.get("domain"))
        ck = (item.get("cookie") or "").strip()
        src = item.get("source") or "chrome"
        if dom and ck and (dom, ck) not in seen:
            seen.add((dom, ck))
            attempts.append((dom, ck, src))

    if cookie_str:
        for dc in _ordered_domains(domains=domains, preferred=preferred):
            if (dc, cookie_str) not in seen:
                seen.add((dc, cookie_str))
                attempts.append((dc, cookie_str, "provided"))

    return attempts


def _escape_curl_val(val):
    return str(val).replace("\\", "\\\\").replace('"', '\\"').replace("\r", "").replace("\n", "")


def _parse_http_raw(raw_bytes):
    """解析 curl -i 输出，返回 (status_code, headers_lower_dict, body_str)。"""
    text = raw_bytes.decode("utf-8", errors="replace")
    rest = text
    status_code = 0
    headers = {}

    while True:
        sep = "\r\n\r\n"
        idx = rest.find(sep)
        if idx == -1:
            sep = "\n\n"
            idx = rest.find(sep)
        if idx == -1:
            return status_code, headers, rest

        head_block = rest[:idx]
        after = rest[idx + len(sep):]
        lines = [ln.strip("\r") for ln in head_block.split("\n") if ln.strip()]
        if not lines or not lines[0].upper().startswith("HTTP/"):
            return status_code, headers, rest

        parts = lines[0].split()
        try:
            status_code = int(parts[1])
        except Exception:
            status_code = 0

        cur_headers = {}
        for ln in lines[1:]:
            if ":" in ln:
                k, v = ln.split(":", 1)
                cur_headers[k.strip().lower()] = v.strip()
        headers = cur_headers
        rest = after

        if status_code == 100:
            continue
        break

    return status_code, headers, rest


def _curl_request(method, url, cookie_str, headers=None, timeout=15, retries=1):
    """通过 /usr/bin/curl 直连发请求，Cookie 走 stdin -K - 避免出现在进程命令行参数中。
    对可重试的网络/超时退出码执行有限退避重试（利用 SSPanel 签到幂等性）。
    """
    cfg_lines = [
        'header = "User-Agent: %s"' % _escape_curl_val(http_client.pick_ua()),
        'header = "Accept-Language: zh-CN,zh;q=0.9,en;q=0.8"',
    ]
    if cookie_str:
        cfg_lines.append('header = "Cookie: %s"' % _escape_curl_val(cookie_str))
    for k, v in (headers or {}).items():
        cfg_lines.append('header = "%s: %s"' % (_escape_curl_val(k), _escape_curl_val(v)))
    cfg_input = ("\n".join(cfg_lines) + "\n").encode("utf-8")

    cmd = [
        "/usr/bin/curl",
        "-sS",
        "-i",
        "--noproxy", "*",
        "--max-time", str(timeout),
        "-X", method,
        "-K", "-",
        url,
    ]

    last_err = None
    for attempt in range(retries + 1):
        try:
            proc = subprocess.run(cmd, input=cfg_input, capture_output=True, timeout=timeout + 5)
        except subprocess.TimeoutExpired as exc:
            last_err = "curl timeout: %s" % exc
            if attempt < retries:
                time.sleep(2.0)
                continue
            raise RuntimeError(last_err)

        if proc.returncode == 0:
            return _parse_http_raw(proc.stdout)

        err = proc.stderr.decode("utf-8", errors="replace").strip()
        last_err = err or ("curl exit %s" % proc.returncode)
        if proc.returncode in RETRYABLE_CURL_CODES and attempt < retries:
            time.sleep(2.0)
            continue
        raise RuntimeError(last_err)

    raise RuntimeError(last_err or "curl request failed")


def _check_user_page(dom, cookie_str):
    """验证单个域名的 /user 登录态，返回 (ok, kind, msg)。"""
    url = "https://%s/user" % dom
    try:
        code, headers, body = _curl_request(
            "GET",
            url,
            cookie_str,
            headers={"Referer": "https://" + dom + "/user"},
            timeout=15,
            retries=1,
        )
    except Exception as exc:
        return False, http_client.ErrorKind.NETWORK, "%s 连接失败：%s" % (dom, exc)

    loc = headers.get("location", "")
    if code in (301, 302, 303, 307, 308):
        if any(h in loc for h in AUTH_HINTS):
            return False, http_client.ErrorKind.AUTH, "%s Cookie 已失效（跳转登录页）" % dom
        return False, http_client.ErrorKind.NETWORK, "%s 重定向异常（%s -> %s）" % (dom, code, loc)

    if code in (403, 429):
        return False, http_client.ErrorKind.RATE_LIMIT, "%s 触发风控/拦截（HTTP %s）" % (dom, code)

    if code != 200:
        return False, http_client.classify_status(code), "%s 返回 HTTP %s" % (dom, code)

    # 仅排除明确的登录页或短公告页；ikuuu /user 正文可能经前端编码/混淆，200 即放行交由 /user/checkin 最终判定
    low = body.lower()
    if "/auth/login" in low and "passwd" in low:
        return False, http_client.ErrorKind.AUTH, "%s 未登录或 Cookie 已失效" % dom

    has_user_marker = any(h in body for h in USER_PAGE_HINTS)
    has_announce = any(h in body for h in ANNOUNCE_HINTS)
    if has_announce and not has_user_marker and len(body) < 15000:
        return False, http_client.ErrorKind.NETWORK, "%s 当前为域名变更公告页" % dom

    return True, http_client.ErrorKind.OK, "登录有效（%s）" % dom


def _post_checkin(dom, cookie_str):
    """发送空请求体、无 Content-Type 的 POST /user/checkin（避免 405）。"""
    checkin_url = "https://%s/user/checkin" % dom
    try:
        code, headers, body = _curl_request(
            "POST",
            checkin_url,
            cookie_str,
            headers={
                "X-Requested-With": "XMLHttpRequest",
                "Origin": "https://" + dom,
                "Referer": "https://" + dom + "/user",
            },
            timeout=15,
            retries=1,
        )
    except Exception as exc:
        return {"ok": False, "auth_fail": False, "retry_next": True, "domain": dom,
                "msg": "签到请求失败（%s）：%s" % (dom, exc)}

    if code in (301, 302, 303, 307, 308):
        return {"ok": False, "auth_fail": True, "retry_next": True, "domain": dom,
                "msg": "Cookie 已失效（%s 签到接口 %s 跳转）" % (dom, code)}
    if code == 405:
        return {"ok": False, "auth_fail": False, "retry_next": True, "domain": dom,
                "msg": "%s 返回 HTTP 405" % dom}
    if code in (403, 429):
        return {"ok": False, "auth_fail": False, "retry_next": True, "domain": dom,
                "msg": "触发风控/限流（HTTP %s，%s）" % (code, dom)}

    text = (body or "").strip()
    if not text.startswith("{"):
        return {"ok": False, "auth_fail": False, "retry_next": True, "domain": dom,
                "msg": "响应非 JSON（HTTP %s，%s）" % (code, dom)}

    try:
        data = json.loads(text)
    except Exception as exc:
        return {"ok": False, "auth_fail": False, "retry_next": True, "domain": dom,
                "msg": "JSON 解析失败（%s）：%s" % (dom, exc)}

    ret = data.get("ret")
    raw_msg = str(data.get("msg") or "").strip()

    # SSPanel-UIM 规范：ret == 1 为签到成功；ret == 0 且含“已签到”为今日已签
    if ret == 1:
        return {
            "ok": True,
            "auth_fail": False,
            "retry_next": False,
            "domain": dom,
            "ret": ret,
            "msg": "签到成功（%s）：%s" % (dom, raw_msg or "签到成功"),
        }

    if any(k in raw_msg for k in ("已经签到", "今日已签到", "已签到", "签到过")):
        return {
            "ok": True,
            "auth_fail": False,
            "retry_next": False,
            "domain": dom,
            "ret": ret,
            "msg": "今日已签（%s）：%s" % (dom, raw_msg),
        }

    return {
        "ok": False,
        "auth_fail": False,
        "retry_next": False,
        "domain": dom,
        "ret": ret,
        "msg": "签到失败（%s，ret=%s）：%s" % (dom, ret, raw_msg or "未知错误"),
    }


def _iter_lazy_attempts(domains, preferred, lazy_cookie_loader, manual_cookie_loader):
    """惰性生成器：先按域名优先级逐个从 Chrome 按需读取 Cookie，全部失败后再试手动兜底。"""
    ordered = _ordered_domains(domains=domains, preferred=preferred)
    seen = set()
    for dom in ordered:
        item = lazy_cookie_loader(dom)
        if item and item.get("cookie"):
            pair = (item["domain"], item["cookie"])
            if pair not in seen:
                seen.add(pair)
                yield item["domain"], item["cookie"], item.get("source") or "chrome"

    if manual_cookie_loader:
        fallback_dom = ordered[0] if ordered else "ikuuu.top"
        m = manual_cookie_loader(fallback_dom)
        if m and m.get("cookie"):
            pair = (m["domain"], m["cookie"])
            if pair not in seen:
                seen.add(pair)
                yield m["domain"], m["cookie"], m.get("source") or "manual"


def run(
    cookie_str=None,
    domains=None,
    preferred_domain=None,
    candidates=None,
    dry=False,
    lazy_cookie_loader=None,
    manual_cookie_loader=None,
):
    """执行 ikuuu 签到或登录校验，支持惰性按需读 Cookie 与单域名异常自动回退。"""
    if lazy_cookie_loader is not None:
        attempt_iter = _iter_lazy_attempts(
            domains, preferred_domain, lazy_cookie_loader, manual_cookie_loader
        )
    else:
        attempt_iter = iter(
            _build_attempts(
                cookie_str, domains=domains, preferred=preferred_domain, candidates=candidates
            )
        )

    errors = []
    all_auth_fail = True
    tried_any = False
    first_dom = _clean_domain(preferred_domain) or (
        _clean_domain(domains[0]) if domains else DEFAULT_DOMAINS[0]
    )

    for dom, ck, src in attempt_iter:
        if not tried_any:
            first_dom = dom
        tried_any = True

        ok, kind, msg = _check_user_page(dom, ck)
        if not ok:
            if kind != http_client.ErrorKind.AUTH:
                all_auth_fail = False
            errors.append(msg)
            continue

        if dry:
            return {
                "ok": True,
                "auth_fail": False,
                "domain": dom,
                "source": src,
                "msg": msg,
            }

        res = _post_checkin(dom, ck)
        res["source"] = src
        if res.get("ok") or not res.get("retry_next"):
            res.pop("retry_next", None)
            return res

        if not res.get("auth_fail"):
            all_auth_fail = False
        errors.append(res.get("msg", dom + " 失败"))

    if not tried_any:
        return {
            "ok": False,
            "auth_fail": True,
            "domain": first_dom,
            "source": "none",
            "msg": "未取到 ikuuu Cookie（请检查 Chrome 登录或 cookies.json）",
        }

    if errors:
        return {
            "ok": False,
            "auth_fail": all_auth_fail,
            "domain": first_dom,
            "msg": "；".join(errors[:3]),
        }

    return {
        "ok": False,
        "auth_fail": False,
        "domain": first_dom,
        "msg": "ikuuu 所有候选域名均不可用",
    }
