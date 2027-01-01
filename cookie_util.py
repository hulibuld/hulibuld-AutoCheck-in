# -*- coding: utf-8 -*-
"""读取 Cookie：优先从 Chrome 自动读取（登录态过期也能自动刷新）；
读不到时退回本地 cookies.json 手动配置（自动过滤模板占位符）。
支持 ikuuu 按域名惰性读取与来源追踪。
"""
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))
COOKIE_FILE = os.path.join(HERE, "cookies.json")
CONFIG_FILE = os.path.join(HERE, "config.json")

BILI_URL = "https://www.bilibili.com"
TIEBA_URL = "https://tieba.baidu.com"
DEFAULT_IKUUU_DOMAINS = (
    "ikuuu.top",
    "ikuuu.one",
    "ikuuu.pw",
    "ikuuu.me",
    "ikuuu.dev",
    "ikuuu.fyi",
)


def _to_str(cookies):
    return "; ".join("%s=%s" % (k, v) for k, v in cookies.items())


def _clean_domain(dom):
    return (dom or "").replace("https://", "").replace("http://", "").strip("/")


def _is_valid_manual_cookie(ck):
    """过滤空串、cookies.sample.json 中文占位符及非 latin-1 字符，防止拼入 HTTP 头报错。"""
    if not ck or not isinstance(ck, str):
        return False
    s = ck.strip()
    if not s or "在这里粘贴" in s:
        return False
    try:
        s.encode("latin-1")
    except UnicodeEncodeError:
        return False
    return True


def _auto(url):
    """用 pycookiecheat 从 Chrome 读指定站点的 Cookie；失败返回 None。"""
    try:
        from pycookiecheat import chrome_cookies
    except Exception:
        return None
    try:
        ck = chrome_cookies(url)
        return ck if ck else None
    except Exception:
        return None


def _manual():
    if not os.path.exists(COOKIE_FILE):
        return {}
    try:
        with open(COOKIE_FILE, "r", encoding="utf-8") as f:
            return json.load(f) or {}
    except Exception:
        return {}


def _ikuuu_domains(domains=None):
    if domains:
        return list(domains)
    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            cfg = json.load(f) or {}
        d = ((cfg.get("tasks") or {}).get("ikuuu") or {}).get("domains")
        if d:
            return list(d)
    except Exception:
        pass
    return list(DEFAULT_IKUUU_DOMAINS)


def _is_valid_ikuuu_cookie(ck):
    if not ck:
        return False
    if "uid" in ck and "key" in ck:
        return True
    if "PHPSESSID" in ck:
        return True
    return False


def load_ikuuu_for_domain(domain):
    """按需从 Chrome 读取单个 ikuuu 域名的有效 Cookie，减少不必要的全域名扫描。"""
    dom_clean = _clean_domain(domain)
    if not dom_clean:
        return None
    ck = _auto("https://" + dom_clean)
    if _is_valid_ikuuu_cookie(ck):
        return {
            "domain": dom_clean,
            "cookie": _to_str(ck),
            "source": "chrome",
        }
    return None


def load_ikuuu_manual(default_domain="ikuuu.top"):
    """读取 cookies.json 中的 ikuuu 手动配置作为兜底（自动过滤模板占位符）。"""
    manual = _manual()
    raw = manual.get("ikuuu")
    fallback_dom = _clean_domain(default_domain) or "ikuuu.top"
    if isinstance(raw, dict):
        c = (raw.get("cookie") or "").strip()
        d = _clean_domain(raw.get("domain"))
        if _is_valid_manual_cookie(c):
            return {
                "domain": d or fallback_dom,
                "cookie": c,
                "source": "manual",
            }
    elif isinstance(raw, str) and _is_valid_manual_cookie(raw):
        return {
            "domain": fallback_dom,
            "cookie": raw.strip(),
            "source": "manual",
        }
    return None


def load_ikuuu_candidates(domains=None, preferred_domain=None):
    """按域名优先级返回所有可用的 (domain, cookie, source) 候选列表。"""
    raw_list = ([preferred_domain] if preferred_domain else []) + _ikuuu_domains(domains)
    candidates = []
    seen = set()

    for dom in raw_list:
        dom_clean = _clean_domain(dom)
        if not dom_clean or dom_clean in seen:
            continue
        seen.add(dom_clean)
        item = load_ikuuu_for_domain(dom_clean)
        if item:
            candidates.append(item)

    manual_item = load_ikuuu_manual(
        default_domain=_clean_domain(preferred_domain) or (raw_list[0] if raw_list else "ikuuu.top")
    )
    if manual_item:
        candidates.append(manual_item)

    return candidates


def load_ikuuu(domains=None, preferred_domain=None):
    """返回首选 {'cookie': str|None, 'domain': str|None, 'source': str}。"""
    cands = load_ikuuu_candidates(domains, preferred_domain=preferred_domain)
    if cands:
        return cands[0]
    return {"cookie": None, "domain": None, "source": "none"}


def load(ikuuu_domains=None, preferred_ikuuu_domain=None, lazy_ikuuu=False):
    """返回 {'bilibili': ..., 'tieba': ..., 'ikuuu': ..., 'ikuuu_domain': ..., 'ikuuu_candidates': [...], 'sources': {...}}"""
    manual = _manual()
    out = {}
    sources = {}
    for key, url, need in (
        ("bilibili", BILI_URL, ("SESSDATA", "bili_jct")),
        ("tieba", TIEBA_URL, ("BDUSS",)),
    ):
        ck = _auto(url)
        if ck and all(n in ck for n in need):
            out[key] = _to_str(ck)
            sources[key] = "chrome"
            continue
        m = (manual.get(key) or "").strip()
        if _is_valid_manual_cookie(m):
            out[key] = m
            sources[key] = "manual"
        else:
            out[key] = None
            sources[key] = "none"

    if lazy_ikuuu:
        # 惰性模式：不预先扫描全部 6 个域名，交给 ikuuu.run() 按优先级按需读取
        out["ikuuu_candidates"] = []
        out["ikuuu"] = None
        out["ikuuu_domain"] = _clean_domain(preferred_ikuuu_domain) or None
        sources["ikuuu"] = "lazy"
    else:
        cands = load_ikuuu_candidates(ikuuu_domains, preferred_domain=preferred_ikuuu_domain)
        out["ikuuu_candidates"] = cands
        out["ikuuu"] = cands[0]["cookie"] if cands else None
        out["ikuuu_domain"] = cands[0]["domain"] if cands else None
        sources["ikuuu"] = (
            "%s(%s)" % (cands[0]["source"], cands[0]["domain"]) if cands else "none"
        )

    out["sources"] = sources
    return out
