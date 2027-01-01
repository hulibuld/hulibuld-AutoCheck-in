# -*- coding: utf-8 -*-
"""B站：每日登录签到（免费用户版）。
只做一件事——带着登录 Cookie 访问一次 B站首页，让服务端结算当天的“每日登录”，
把该发的硬币/经验领到手；然后读账户报告并校验每日登录奖励状态。不投币、不开大会员、不刷播放。
"""
import time

import http_client

NAV = "https://api.bilibili.com/x/web-interface/nav"
HOME = "https://www.bilibili.com/"
REWARD = "https://api.bilibili.com/x/member/web/exp/reward"

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")


def build_session(cookie_str):
    return http_client.build_session(
        cookie_str=cookie_str,
        ua=UA,
        headers={
            "Referer": "https://www.bilibili.com/",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Origin": "https://www.bilibili.com",
        },
    )


def _visit_home(s):
    try:
        resp = http_client.request_with_retry(s, "GET", HOME, retries=1, timeout=15)
        if resp.status_code >= 400:
            return "HTTP %s" % resp.status_code
        return None
    except Exception as e:
        return str(e)


def _fetch_reward(s):
    resp = http_client.request_with_retry(
        s,
        "GET",
        REWARD,
        retries=1,
        timeout=15,
        headers={
            "Referer": "https://www.bilibili.com/",
            "Accept": "application/json, text/plain, */*",
        },
    )
    return resp.json()


def run(cookie_str, dry=False):
    """返回 dict：ok / login / uname / coin / msg"""
    s = build_session(cookie_str)
    home_err = None

    if not dry:
        # 访问首页，触发当日登录结算（相当于“登录签到”）
        home_err = _visit_home(s)
        time.sleep(1)

    try:
        nav_resp = http_client.request_with_retry(
            s,
            "GET",
            NAV,
            retries=2,
            timeout=15,
            headers={"Accept": "application/json, text/plain, */*"},
        )
        nav = nav_resp.json()
    except Exception as e:
        return {"ok": False, "login": False, "msg": "B站接口请求失败：%s" % e}

    data = nav.get("data", {}) or {}
    if not data.get("isLogin"):
        return {"ok": False, "login": False, "msg": "B站未登录，Cookie 可能已过期"}

    uname = data.get("uname", "未知")
    coin = data.get("money", "?")
    lvl = (data.get("level_info", {}) or {}).get("current_level", "?")

    if dry:
        msg = "账号 %s（Lv%s），当前硬币 %s；登录有效" % (uname, lvl, coin)
        return {"ok": True, "login": True, "uname": uname, "coin": coin, "msg": msg}

    # 校验当日登录奖励结算状态（异常时降级跳过，不阻断主流程）
    reward_note = "已完成当日登录访问"
    try:
        rj = _fetch_reward(s)
        rcode = rj.get("code")
        if rcode == -101:
            return {"ok": False, "login": False, "msg": "B站登录态失效（reward 返回 -101）"}
        if rcode == 0:
            login_done = bool((rj.get("data") or {}).get("login"))
            if not login_done:
                # 仅补访 1 次首页并复查 1 次，防止死循环
                retry_err = _visit_home(s)
                if retry_err and not home_err:
                    home_err = retry_err
                time.sleep(1)
                rj2 = _fetch_reward(s)
                if rj2.get("code") == 0:
                    login_done = bool((rj2.get("data") or {}).get("login"))
            reward_note = "今日登录奖励已结算" if login_done else "登录访问完成（奖励暂未确认结算）"
        else:
            reward_note = "登录访问完成（reward 校验跳过，code=%s）" % rcode
    except Exception:
        reward_note = "登录访问完成（reward 校验跳过）"

    msg = "账号 %s（Lv%s），当前硬币 %s；%s" % (uname, lvl, coin, reward_note)
    if home_err:
        msg += "（首页访问告警：%s）" % home_err
    return {"ok": True, "login": True, "uname": uname, "coin": coin, "msg": msg}
