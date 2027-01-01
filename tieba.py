# -*- coding: utf-8 -*-
"""贴吧：把你关注的每个吧都做“今天的”签到（免费）。
只签当天，绝不使用“补签”（补签=花钱补前几天漏签的，脚本不调用任何补签接口）。
流程：取 tbs → 先试一次一键签到 → 拉关注列表 → 跳过一键已签成功的吧，逐个签到剩余吧。
"""
import hashlib
import random
import time

import http_client

WEB = "https://tieba.baidu.com"
TBS_URL = WEB + "/dc/common/tbs"
LIKE_URL = WEB + "/c/f/forum/like"
SIGN_URL = WEB + "/c/c/forum/sign"
MSIGN_URL = WEB + "/c/c/forum/msign"
SIGN_KEY = "tiebaclient!!!"

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
CLIENT_VERSION = "12.64.1.1"


def build_session(cookie_str):
    return http_client.build_session(
        cookie_str=cookie_str,
        ua=UA,
        headers={"Referer": WEB + "/"},
    )


def _bduss(cookie_str):
    for part in cookie_str.split(";"):
        part = part.strip()
        if part.startswith("BDUSS="):
            return part.split("=", 1)[1]
    return ""


def _signed(data):
    """贴吧接口签名：参数按 key 排序拼接 + 固定盐做 MD5 大写。"""
    raw = "".join("%s=%s" % (k, data[k]) for k in sorted(data))
    data = dict(data)
    data["sign"] = hashlib.md5((raw + SIGN_KEY).encode("utf-8")).hexdigest().upper()
    return data


def get_tbs(s):
    try:
        r = http_client.request_with_retry(s, "GET", TBS_URL, retries=2, timeout=15).json()
    except Exception as e:
        return None, "贴吧 tbs 接口请求失败：%s" % e
    if int(r.get("is_login", 0)) != 1 or not r.get("tbs"):
        return None, "贴吧未登录或 BDUSS 已失效"
    return r.get("tbs"), None


def _extract_msign_signed(resp_json):
    """防御性解析 msign 响应中的已签成功贴吧集合。
    仅当单项显式携带成功/已签标志时才加入跳过集合；字段缺失或结构变化时安全退化为空集合，绝不漏签。
    """
    signed_fids = set()
    signed_kws = set()
    info = resp_json.get("info")
    if not isinstance(info, list):
        return signed_fids, signed_kws

    for item in info:
        if not isinstance(item, dict):
            continue
        is_ok = False
        if str(item.get("signed", "")) == "1" or str(item.get("is_sign_in", "")) == "1":
            is_ok = True
        elif isinstance(item.get("error"), dict):
            eno = str(item["error"].get("errno", ""))
            if eno in ("0", "160002"):
                is_ok = True
        elif "error_code" in item and str(item.get("error_code", "")) in ("0", "160002"):
            is_ok = True

        if not is_ok:
            continue

        fid = item.get("forum_id") or item.get("fid") or item.get("id")
        kw = item.get("forum_name") or item.get("name") or item.get("kw")
        if fid is not None and str(fid).strip():
            signed_fids.add(str(fid).strip())
        if isinstance(kw, str) and kw.strip():
            signed_kws.add(kw.strip())

    return signed_fids, signed_kws


def oneclick_sign(s):
    form = {"_client_version": CLIENT_VERSION, "subapp_type": "hybrid"}
    try:
        r = http_client.request_with_retry(
            s,
            "POST",
            MSIGN_URL,
            retries=1,
            timeout=25,
            data=form,
            headers={"Subapp-Type": "hybrid"},
        )
        j = r.json()
    except Exception:
        return {
            "ok": False,
            "signed_fids": set(),
            "signed_kws": set(),
            "msg": "一键签到无响应（不影响逐吧签到）",
        }
    err = j.get("error") or {}
    errno = err.get("errno")
    try:
        errno = int(errno)
    except Exception:
        errno = 0

    signed_fids, signed_kws = _extract_msign_signed(j)
    if str(j.get("error_code", "0")) == "0" and errno == 0:
        return {
            "ok": True,
            "signed_fids": signed_fids,
            "signed_kws": signed_kws,
            "msg": "一键签到成功",
        }
    if errno in (340011, 340016):
        return {
            "ok": False,
            "limited": True,
            "signed_fids": signed_fids,
            "signed_kws": signed_kws,
            "msg": "一键签到被限速（多在 0-1 点高峰期）",
        }
    return {
        "ok": False,
        "signed_fids": signed_fids,
        "signed_kws": signed_kws,
        "msg": err.get("usermsg") or err.get("errmsg") or ("error_code=%s" % j.get("error_code")),
    }


def get_forums(s, bduss):
    forums = []
    page = 1
    while True:
        data = {
            "BDUSS": bduss, "_client_type": "2",
            "_client_id": "wappc_1534235498291_488", "_client_version": "9.7.8.0",
            "_phone_imei": "000000000000000", "from": "1008621y",
            "page_no": str(page), "page_size": "200", "model": "MI+5",
            "net_type": "1", "timestamp": str(int(time.time())), "vcode_tag": "11",
        }
        r = http_client.request_with_retry(
            s, "POST", LIKE_URL, retries=2, timeout=15, data=_signed(data)
        ).json()
        fl = r.get("forum_list") or {}
        for t in ("non-gconforum", "gconforum"):
            items = fl.get(t)
            if isinstance(items, list):
                forums.extend(items)
            elif isinstance(items, dict):
                forums.append(items)
        if str(r.get("has_more")) != "1":
            break
        page += 1
        time.sleep(random.uniform(1.0, 2.0))
    return forums


def sign_one(s, bduss, tbs, fid, kw):
    data = {
        "_client_type": "2", "_client_version": "9.7.8.0",
        "_phone_imei": "000000000000000", "model": "MI+5", "net_type": "1",
        "BDUSS": bduss, "fid": fid, "kw": kw, "tbs": tbs,
        "timestamp": str(int(time.time())),
    }
    return http_client.request_with_retry(
        s, "POST", SIGN_URL, retries=1, timeout=15, data=_signed(data)
    ).json()


def run(cookie_str, dry=False):
    s = build_session(cookie_str)
    bduss = _bduss(cookie_str)
    tbs, err = get_tbs(s)
    if err:
        return {"ok": False, "login": False, "msg": err}
    if dry:
        return {"ok": True, "login": True, "msg": "贴吧登录有效（tbs 获取成功）"}

    oc = oneclick_sign(s)
    signed_fids = oc.get("signed_fids") or set()
    signed_kws = oc.get("signed_kws") or set()

    try:
        forums = get_forums(s, bduss)
    except Exception as e:
        return {"ok": False, "login": True, "msg": "获取关注列表失败：%s" % e}

    total = len(forums)
    if total == 0:
        return {
            "ok": True,
            "login": True,
            "forums": [],
            "shielded": [],
            "msg": "没有获取到关注的吧（列表为空）",
        }

    succ = already = shield = fail = 0
    shielded_kws = []
    fail_details = []
    sent_count = 0

    for f in forums:
        fid = str(f.get("id") or f.get("fid") or "").strip()
        kw = (f.get("name") or f.get("forum_name") or "").strip()
        if not fid or not kw:
            continue

        # 跳过一键签到已明确签成功的吧，省去重复请求与休眠
        if fid in signed_fids or kw in signed_kws:
            already += 1
            continue

        try:
            r = sign_one(s, bduss, tbs, fid, kw)
            ec = str(r.get("error_code", ""))
            if ec == "0":
                succ += 1
            elif ec == "160002":
                already += 1
            elif ec == "340006":
                shield += 1
                shielded_kws.append(kw)
            elif ec in ("340011", "340016"):
                time.sleep(random.uniform(5, 10))
                r2 = sign_one(s, bduss, tbs, fid, kw)
                ec2 = str(r2.get("error_code", ""))
                if ec2 == "0":
                    succ += 1
                elif ec2 == "160002":
                    already += 1
                elif ec2 == "340006":
                    shield += 1
                    shielded_kws.append(kw)
                else:
                    fail += 1
                    fail_details.append("%s(code=%s)" % (kw, ec2 or "?"))
            else:
                fail += 1
                fail_details.append("%s(code=%s)" % (kw, ec or "?"))
        except Exception as exc:
            fail += 1
            fail_details.append("%s(%s)" % (kw, type(exc).__name__))

        sent_count += 1
        time.sleep(random.uniform(1.0, 2.0))
        if sent_count % 10 == 0:
            time.sleep(random.uniform(3, 6))

    msg = ("关注 %d 个吧｜本次新签 %d，今天已签过 %d，被屏蔽 %d，未成功 %d"
           % (total, succ, already, shield, fail))
    if fail_details:
        msg += "（失败：%s）" % "；".join(fail_details[:5])
    if oc.get("msg"):
        msg += "｜一键签到：%s" % oc.get("msg")
    return {
        "ok": (fail == 0),
        "login": True,
        "total": total,
        "succ": succ,
        "already": already,
        "shield": shield,
        "fail": fail,
        "forums": forums,
        "shielded": shielded_kws,
        "msg": msg,
    }
