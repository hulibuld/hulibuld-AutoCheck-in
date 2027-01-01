# -*- coding: utf-8 -*-
"""贴吧每日点赞：对每个关注的吧给最新一条正常帖点一个主楼赞。
纯 HTTP 客户端协议实现，无需下载贴吧 App；直接复用 tieba.py 的域名、登录态与签名函数。
"""
import datetime
import hashlib
import random
import time
import urllib.parse
import uuid

import http_client
import tieba

FRS_PAGE_URL = tieba.WEB + "/c/f/frs/page"
OP_AGREE_URL = tieba.WEB + "/c/c/agree/opAgree"

# 12.64.1.1 保留完整 thread_list[] 字段，避免 >=12.65 迁移到 feed_list
FRS_CLIENT_VERSION = "12.64.1.1"
AGREE_CLIENT_VERSION = "12.41.7.1"
BDTB_UA = "bdtb for Android " + FRS_CLIENT_VERSION

RATE_LIMIT_CODES = {"3280004", "340011", "340016"}
AUTH_CODES = {"1", "110001"}
SKIP_ERROR_CODES = {"340006", "300003", "300001", "40", "41"}
ALREADY_AGREE_HINTS = ("已经赞过", "点过赞", "已赞", "重复", "取消赞")
COOLDOWN_HINTS = ("等级", "封禁", "屏蔽", "不存在", "无权", "禁止", "黑名单", "关闭", "升级中", "暂不开放")


def generate_cuid():
    """生成稳定的 32 位大写 hex cuid，首次生成后持久化到 state.json。"""
    return hashlib.md5(uuid.uuid4().hex.encode("utf-8")).hexdigest().upper()


def _as_int(val, default=0):
    try:
        return int(val)
    except Exception:
        return default


def _parse_feed_fallback(resp_json):
    """兼容新版 page_data.feed_list[].feed.business_info 结构。"""
    threads = []
    feed_list = ((resp_json.get("page_data") or {}).get("feed_list")) or []
    for item in feed_list:
        feed = (item or {}).get("feed") or {}
        binfo = feed.get("business_info") or []
        kv = {}
        for entry in binfo:
            if isinstance(entry, dict) and "key" in entry:
                kv[entry["key"]] = entry.get("value")
        tid = kv.get("thread_id") or feed.get("id")
        if tid:
            threads.append({
                "tid": tid,
                "title": kv.get("title") or "",
                "is_top": _as_int(kv.get("is_top", 0)),
                "is_tiebaplus_ad": kv.get("is_tiebaplus_ad", "0"),
                "is_notice": _as_int(kv.get("is_notice", 0)),
                "is_vote": _as_int(kv.get("is_vote", 0)),
                "is_live": _as_int(kv.get("is_live", 0)),
            })
    return threads


def fetch_threads(session, bduss, kw, cuid):
    """调用客户端 /c/f/frs/page 获取吧内首页帖子列表。"""
    data = {
        "BDUSS": bduss,
        "_client_id": "wappc_1534235498291_488",
        "_client_type": "2",
        "_client_version": FRS_CLIENT_VERSION,
        "cuid": cuid,
        "from": "tieba",
        "kw": kw,
        "pn": "1",
        "q_type": "2",
        "rn": "30",
        "timestamp": str(int(time.time())),
        "with_group": "1",
    }
    resp = http_client.request_with_retry(
        session,
        "POST",
        FRS_PAGE_URL,
        retries=2,
        timeout=15,
        data=tieba._signed(data),
        headers={"User-Agent": BDTB_UA},
    )
    j = resp.json()
    ec = str(j.get("error_code", "0"))
    if ec != "0":
        errmsg = j.get("error_msg") or (j.get("error") or {}).get("errmsg") or ("error_code=" + ec)
        return None, ec, errmsg

    threads = j.get("thread_list") or []
    if not threads:
        threads = _parse_feed_fallback(j)
    return threads, "0", None


def pick_latest_thread(threads, skip_pinned=True, skip_ad=True):
    """从首页帖子列表中选出最新一条合格且未点过赞的普通帖。"""
    for t in threads or []:
        if not isinstance(t, dict):
            continue
        tid = str(t.get("tid") or t.get("id") or "").strip()
        if not tid or tid == "0":
            continue
        if skip_pinned and (
            _as_int(t.get("is_top")) != 0
            or _as_int(t.get("is_membertop")) != 0
            or _as_int(t.get("is_notice")) != 0
        ):
            continue
        if skip_ad and (
            str(t.get("is_tiebaplus_ad", "0")) != "0"
            or _as_int(t.get("is_ad")) != 0
            or _as_int(t.get("is_activity")) != 0
            or _as_int(t.get("is_novel")) != 0
        ):
            continue
        if (
            _as_int(t.get("is_vote")) != 0
            or _as_int(t.get("is_live")) != 0
            or _as_int(t.get("is_livepost")) != 0
        ):
            continue
        agree_info = t.get("agree")
        if isinstance(agree_info, dict) and _as_int(agree_info.get("has_agree")) == 1:
            continue
        title = (t.get("title") or t.get("abstract") or "").strip()
        if isinstance(title, list):
            title = ""
        return {
            "tid": tid,
            "first_post_id": str(t.get("first_post_id") or "0"),
            "title": str(title)[:60],
        }
    return None


def agree_thread(session, bduss, tbs, tid, cuid, kw):
    """给指定主题帖点主楼赞（obj_type=3, post_id=0, op_type=0, agree_type=2）。"""
    data = {
        "BDUSS": bduss,
        "_client_type": "2",
        "_client_version": AGREE_CLIENT_VERSION,
        "agree_type": "2",
        "cuid": cuid,
        "from": "tieba",
        "obj_type": "3",
        "op_type": "0",
        "post_id": "0",
        "tbs": tbs,
        "thread_id": str(tid),
        "timestamp": str(int(time.time())),
    }
    encoded_kw = urllib.parse.quote(kw, safe="")
    resp = http_client.request_with_retry(
        session,
        "POST",
        OP_AGREE_URL,
        retries=1,
        timeout=15,
        data=tieba._signed(data),
        headers={
            "User-Agent": "bdtb for Android " + AGREE_CLIENT_VERSION,
            "Referer": tieba.WEB + "/f?kw=" + encoded_kw,
        },
    )
    return resp.json()


def _classify_agree_result(res):
    aec = str(res.get("error_code", ""))
    aerr = str(res.get("error_msg") or (res.get("error") or {}).get("errmsg") or "")
    if aec == "0":
        return "ok", aec, aerr
    if aec in AUTH_CODES:
        return "auth", aec, aerr
    if aec in RATE_LIMIT_CODES:
        return "rate_limit", aec, aerr
    if any(h in aerr for h in ALREADY_AGREE_HINTS):
        return "already", aec, aerr
    if any(h in aerr for h in COOLDOWN_HINTS):
        return "cooldown", aec, aerr
    return "fail", aec, aerr


def _in_cooldown(cooldown_map, kw, today_str):
    until = (cooldown_map or {}).get(kw)
    if not until:
        return False
    return str(until) >= today_str


def run(
    cookie_str,
    cfg=None,
    state=None,
    save_state_cb=None,
    dry=False,
    preloaded_forums=None,
    skip_forums=None,
):
    """执行贴吧每吧最新帖点赞。"""
    cfg = cfg or {}
    state = state if state is not None else {}

    if not cookie_str:
        return {
            "ok": False,
            "auth_fail": True,
            "msg": "未取到贴吧 Cookie（请检查 Chrome 登录或 cookies.json）",
        }

    s = tieba.build_session(cookie_str)
    bduss = tieba._bduss(cookie_str)
    tbs, err = tieba.get_tbs(s)
    if err:
        return {"ok": False, "auth_fail": True, "msg": err}

    if not state.get("cuid"):
        state["cuid"] = generate_cuid()
        if save_state_cb and not dry:
            save_state_cb()
    cuid = state["cuid"]

    if preloaded_forums is not None:
        forums = preloaded_forums
    else:
        try:
            forums = tieba.get_forums(s, bduss)
        except Exception as exc:
            return {"ok": False, "auth_fail": False, "msg": "获取关注列表失败：%s" % exc}

    if not forums:
        return {"ok": True, "auth_fail": False, "msg": "没有获取到关注的吧（列表为空）"}

    today = datetime.date.today().isoformat()
    like_buckets = state.setdefault("like", {})
    today_liked = like_buckets.setdefault(today, {})
    cooldown_map = state.setdefault("like_cooldown", {})

    # 裁剪超过 3 天的历史点赞记录
    cutoff_3d = (datetime.date.today() - datetime.timedelta(days=3)).isoformat()
    for old_d in list(like_buckets.keys()):
        if old_d < cutoff_3d:
            like_buckets.pop(old_d, None)

    blacklist = set(cfg.get("blacklist") or [])
    skip_set = set(skip_forums or [])
    max_forums = _as_int(cfg.get("max_forums", 0))
    skip_pinned = bool(cfg.get("skip_pinned", True))
    skip_ad = bool(cfg.get("skip_ad", True))
    min_delay = float(cfg.get("min_delay", 1.5))
    max_delay = float(cfg.get("max_delay", 3.5))
    rest_every = _as_int(cfg.get("rest_every", 20))
    rest_min = float(cfg.get("rest_min", 15))
    rest_max = float(cfg.get("rest_max", 30))
    cooldown_days = _as_int(cfg.get("cooldown_days", 7))

    limiter = http_client.RateLimiter(min_delay=min_delay, max_delay=max_delay)

    total = len(forums)
    target_forums = forums[:max_forums] if max_forums > 0 else forums

    succ = already = skipped = fail = 0
    failures = []
    dry_items = []
    rate_limit_hits = 0
    actions_since_rest = 0
    dirty_count = 0

    def _flush_state():
        nonlocal dirty_count
        if save_state_cb and dirty_count > 0 and not dry:
            save_state_cb()
            dirty_count = 0

    for f in target_forums:
        kw = (f.get("name") or f.get("forum_name") or "").strip()
        if not kw:
            continue

        if kw in blacklist or kw in skip_set:
            skipped += 1
            continue

        if not dry and kw in today_liked:
            already += 1
            continue

        if not dry and _in_cooldown(cooldown_map, kw, today):
            skipped += 1
            continue

        limiter.wait()
        try:
            threads, ec, errmsg = fetch_threads(s, bduss, kw, cuid)
        except Exception as exc:
            fail += 1
            failures.append("%s-取帖异常(%s)" % (kw, exc))
            continue

        if ec != "0":
            if ec in AUTH_CODES:
                _flush_state()
                return {
                    "ok": False,
                    "auth_fail": True,
                    "msg": "贴吧登录态失效（%s：%s）" % (kw, errmsg),
                }
            if ec in SKIP_ERROR_CODES or any(h in str(errmsg) for h in COOLDOWN_HINTS):
                skipped += 1
                if not dry and cooldown_days > 0:
                    until = (datetime.date.today() + datetime.timedelta(days=cooldown_days)).isoformat()
                    cooldown_map[kw] = until
                    dirty_count += 1
            else:
                fail += 1
                failures.append("%s-取帖失败(%s)" % (kw, errmsg))
            continue

        cand = pick_latest_thread(threads, skip_pinned=skip_pinned, skip_ad=skip_ad)
        if not cand:
            skipped += 1
            if dry:
                dry_items.append("%s -> [无合格帖跳过]" % kw)
            continue

        if dry:
            dry_items.append("%s -> tid=%s | %s" % (kw, cand["tid"], cand["title"] or "(无标题)"))
            succ += 1
            continue

        # 模拟进吧后短暂停顿再点赞，降低风控概率
        time.sleep(random.uniform(0.5, 1.5))

        try:
            res = agree_thread(s, bduss, tbs, cand["tid"], cuid, kw)
        except Exception as exc:
            fail += 1
            failures.append("%s-点赞异常(%s)" % (kw, exc))
            continue

        kind, aec, aerr = _classify_agree_result(res)

        if kind == "rate_limit":
            rate_limit_hits += 1
            _flush_state()
            if rate_limit_hits == 1:
                time.sleep(random.uniform(60, 90))
                try:
                    res2 = agree_thread(s, bduss, tbs, cand["tid"], cuid, kw)
                    kind, aec, aerr = _classify_agree_result(res2)
                    if kind == "rate_limit":
                        rate_limit_hits += 1
                except Exception as exc:
                    fail += 1
                    failures.append("%s-限流重试异常(%s)" % (kw, exc))
                    continue

        if kind == "ok":
            succ += 1
            today_liked[kw] = cand["tid"]
            dirty_count += 1
            actions_since_rest += 1
        elif kind == "auth":
            _flush_state()
            return {
                "ok": False,
                "auth_fail": True,
                "msg": "贴吧点赞鉴权失效（%s：%s）" % (kw, aerr or aec),
            }
        elif kind == "rate_limit":
            fail += 1
            failures.append("%s-风控限流(%s)" % (kw, aec))
            _flush_state()
            if rate_limit_hits >= 2:
                failures.append("触发连续风控提前止损，待补跑续传")
                break
        elif kind == "already":
            already += 1
            today_liked[kw] = cand["tid"]
            dirty_count += 1
        elif kind == "cooldown":
            skipped += 1
            if cooldown_days > 0:
                until = (datetime.date.today() + datetime.timedelta(days=cooldown_days)).isoformat()
                cooldown_map[kw] = until
                dirty_count += 1
        else:
            fail += 1
            failures.append("%s-%s" % (kw, aerr or ("code=" + aec)))

        if dirty_count >= 5:
            _flush_state()

        if rest_every > 0 and actions_since_rest >= rest_every:
            time.sleep(random.uniform(rest_min, rest_max))
            actions_since_rest = 0

    _flush_state()

    if dry:
        msg = "预览 %d/%d 个吧｜可赞 %d，跳过 %d，失败 %d" % (
            len(target_forums), total, succ, skipped, fail
        )
        if failures:
            msg += "（失败：%s）" % "；".join(failures[:5])
        return {
            "ok": (fail == 0),
            "auth_fail": False,
            "dry_items": dry_items,
            "msg": msg,
        }

    msg = "%d 个吧｜成功 %d，今日已赞 %d，跳过 %d，失败 %d" % (
        len(target_forums), succ, already, skipped, fail
    )
    if failures:
        msg += "（失败：%s）" % "；".join(failures[:5])
        if len(failures) > 5:
            msg += " 等%d项" % len(failures)

    return {
        "ok": (fail == 0),
        "auth_fail": False,
        "total": len(target_forums),
        "succ": succ,
        "already": already,
        "skipped": skipped,
        "fail": fail,
        "msg": msg,
    }
