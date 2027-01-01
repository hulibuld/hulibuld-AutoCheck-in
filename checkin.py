# -*- coding: utf-8 -*-
"""主程序：调度 B站 / 贴吧签到 / ikuuu / 贴吧点赞，支持任务级幂等、断点续传、日志清理与分级通知。

用法：
  python checkin.py [run] [--only bilibili,ikuuu] [--force] [--retry-only] [--jitter]
  python checkin.py check        （兼容旧参数 --check）
  python checkin.py status       查看今日各任务状态
  python checkin.py like --dry   预览各吧待点赞候选帖（不发写请求）
"""
import argparse
import datetime
import fcntl
import hashlib
import json
import os
import random
import socket
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
LOG_DIR = os.path.join(HERE, "logs")
STATE_PATH = os.path.join(HERE, "state.json")
CONFIG_PATH = os.path.join(HERE, "config.json")
LOCK_PATH = os.path.join(HERE, ".checkin.lock")

# 固定执行顺序：三个快签到先落袋，耗时的贴吧点赞最后跑
TASK_ORDER = ("bilibili", "tieba_sign", "ikuuu", "tieba_like")
TIEBA_TASKS = {"tieba_sign", "tieba_like"}
TASK_LABELS = {
    "bilibili": "B站",
    "tieba_sign": "贴吧",
    "ikuuu": "ikuuu",
    "tieba_like": "贴吧点赞",
}

STATUS_DONE = "done"
STATUS_RETRYABLE = "retryable_fail"
STATUS_AUTH = "auth_fail"

NETWORK_ERR_HINTS = (
    "ConnectionError",
    "Timeout",
    "NameResolutionError",
    "Failed to resolve",
    "Max retries exceeded",
    "请求失败",
    "连接失败",
)


def load_json(path, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else default
    except Exception:
        return default


def save_json_atomic(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    try:
        os.chmod(tmp, 0o600)
    except Exception:
        pass
    os.replace(tmp, path)


def load_config():
    raw = load_json(CONFIG_PATH, {})
    tasks = raw.get("tasks")
    if not isinstance(tasks, dict):
        # 兼容 v1 旧配置
        tasks = {
            "bilibili": {"enabled": bool(raw.get("bili_enabled", True))},
            "tieba_sign": {"enabled": bool(raw.get("tieba_enabled", True))},
            "ikuuu": {"enabled": True, "domains": ["ikuuu.top", "ikuuu.one", "ikuuu.pw", "ikuuu.me"]},
            "tieba_like": {"enabled": True, "max_forums": 0},
        }
    return {
        "tasks": tasks,
        "jitter_minutes": max(0, int(raw.get("jitter_minutes", 20))),
        "log_keep_days": max(1, int(raw.get("log_keep_days", 3))),
        "avoid_tieba_midnight": bool(raw.get("avoid_tieba_midnight", True)),
        "notify_on_success": bool(raw.get("notify_on_success", True)),
    }


def load_state(today):
    st = load_json(STATE_PATH, {})
    if st.get("date") != today:
        # 跨天保留持久化字段（cuid、历史 like、like_cooldown、ikuuu_last_domain），重置当日任务与通知去重签名
        st = {
            "date": today,
            "tasks": {},
            "like": st.get("like") if isinstance(st.get("like"), dict) else {},
            "like_cooldown": st.get("like_cooldown") if isinstance(st.get("like_cooldown"), dict) else {},
            "cuid": st.get("cuid") or "",
            "ikuuu_last_domain": st.get("ikuuu_last_domain") or "",
            "last_fail_notify_sig": "",
        }
    else:
        st.setdefault("tasks", {})
        st.setdefault("like", {})
        st.setdefault("like_cooldown", {})
        st.setdefault("cuid", "")
        st.setdefault("ikuuu_last_domain", "")
        st.setdefault("last_fail_notify_sig", "")
        # 兼容旧 state.json 仅有 {"date": today} 的情况
        if not st["tasks"] and "like" not in load_json(STATE_PATH, {}):
            st["tasks"]["bilibili"] = {"status": STATUS_DONE, "msg": "兼容旧状态：今日已签"}
            st["tasks"]["tieba_sign"] = {"status": STATUS_DONE, "msg": "兼容旧状态：今日已签"}
    return st


def cleanup_logs(keep_days=3):
    os.makedirs(LOG_DIR, exist_ok=True)
    keep_days = max(1, int(keep_days))
    cutoff = (datetime.date.today() - datetime.timedelta(days=keep_days - 1)).isoformat()
    for name in os.listdir(LOG_DIR):
        full = os.path.join(LOG_DIR, name)
        if not os.path.isfile(full):
            continue
        if name in ("launchd.out.log", "launchd.err.log"):
            try:
                if os.path.getsize(full) > 128 * 1024:
                    with open(full, "rb") as f:
                        f.seek(-32 * 1024, os.SEEK_END)
                        tail = f.read()
                    with open(full, "wb") as f:
                        f.write(tail)
            except Exception:
                pass
            continue
        if name.endswith(".log") and len(name) == 14:  # YYYY-MM-DD.log
            if name[:10] < cutoff:
                try:
                    os.remove(full)
                except Exception:
                    pass


def write_log(lines):
    os.makedirs(LOG_DIR, exist_ok=True)
    today = datetime.date.today().isoformat()
    path = os.path.join(LOG_DIR, today + ".log")
    ts = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with open(path, "a", encoding="utf-8") as f:
        for ln in lines:
            f.write("[%s] %s\n" % (ts, ln))


def notify(title, message, subtitle=None):
    try:
        if subtitle:
            script = "display notification %s with title %s subtitle %s" % (
                json.dumps(message, ensure_ascii=False),
                json.dumps(title, ensure_ascii=False),
                json.dumps(subtitle, ensure_ascii=False),
            )
        else:
            script = "display notification %s with title %s" % (
                json.dumps(message, ensure_ascii=False),
                json.dumps(title, ensure_ascii=False),
            )
        subprocess.run(["osascript", "-e", script], timeout=10)
    except Exception:
        pass


def _short_fail_notice(fail_parts, today):
    """生成适合 macOS 通知中心单行展示的精简失败摘要。"""
    head = fail_parts[0] if fail_parts else "存在未完成任务"
    if len(fail_parts) > 1:
        head = "%s（共 %d 项异常）" % (head, len(fail_parts))
    if len(head) > 80:
        head = head[:77] + "…"
    return "%s｜详见 logs/%s.log" % (head, today)


def _fail_notify_signature(today, fail_records):
    raw = "|".join("%s:%s:%s" % (n, st, msg[:40]) for n, st, msg in fail_records)
    digest = hashlib.md5(raw.encode("utf-8")).hexdigest()[:12]
    return "%s|%s" % (today, digest)


def wait_for_network(max_wait=30, interval=2):
    """唤醒后轻量联网探测：轮询多个目标域名 DNS；超时后记告警日志并放行，不静默退出。"""
    hosts = ("www.bilibili.com", "tieba.baidu.com")
    deadline = time.monotonic() + max(0, max_wait)
    while True:
        for h in hosts:
            try:
                socket.getaddrinfo(h, 443, type=socket.SOCK_STREAM)
                return True
            except OSError:
                continue
        if time.monotonic() >= deadline:
            return False
        time.sleep(interval)


def _is_network_failure(res):
    msg = str(res.get("msg") or "")
    return any(h in msg for h in NETWORK_ERR_HINTS)


def _run_with_outer_retry(fn, retries=2):
    """在调度层对网络/DNS 瞬断做有限退避重试。"""
    last = None
    for attempt in range(retries + 1):
        try:
            res = fn()
        except Exception as exc:
            res = {"ok": False, "auth_fail": False, "msg": "异常 %s" % exc}
        last = res
        if res.get("ok") or res.get("auth_fail") or (res.get("login") is False):
            return res
        if _is_network_failure(res) and attempt < retries:
            time.sleep(2.0 * (attempt + 1))
            continue
        return res
    return last


def _select_tasks_to_run(cfg, state, now, only=None, force=False, retry_only=False):
    """计算本次需要执行的任务列表，支持凌晨 0 点贴吧高峰规避。"""
    if only:
        selected = [x.strip() for x in only.split(",") if x.strip() in TASK_ORDER]
    else:
        selected = [
            name for name in TASK_ORDER
            if ((cfg["tasks"].get(name)) or {}).get("enabled", True)
        ]

    avoid_midnight = bool(cfg.get("avoid_tieba_midnight", True)) and (not force) and (now.hour == 0)
    to_run = []
    skipped_midnight = []

    for name in selected:
        rec = (state.get("tasks") or {}).get(name) or {}
        st = rec.get("status")
        if not force:
            if st == STATUS_DONE:
                continue
            if retry_only and st == STATUS_AUTH:
                continue
        if avoid_midnight and name in TIEBA_TASKS:
            skipped_midnight.append(name)
            continue
        to_run.append(name)

    return to_run, skipped_midnight


def _execute_task(name, cfg, cookies, state, save_cb, shared_ctx=None, dry=False):
    tcfg = (cfg["tasks"].get(name)) or {}
    shared_ctx = shared_ctx if shared_ctx is not None else {}

    if name == "bilibili":
        if not cookies.get("bilibili"):
            return {"ok": False, "auth_fail": True, "msg": "未取到 Cookie（请检查 Chrome 登录或 cookies.json）"}
        from bili import run as bili_run
        res = _run_with_outer_retry(lambda: bili_run(cookies["bilibili"], dry=dry))
        if not res.get("ok") and res.get("login") is False and not _is_network_failure(res):
            res["auth_fail"] = True
        return res

    if name == "tieba_sign":
        if not cookies.get("tieba"):
            return {"ok": False, "auth_fail": True, "msg": "未取到 Cookie（请检查 Chrome 登录或 cookies.json）"}
        from tieba import run as tieba_run
        res = _run_with_outer_retry(lambda: tieba_run(cookies["tieba"], dry=dry))
        if not res.get("ok") and res.get("login") is False and not _is_network_failure(res):
            res["auth_fail"] = True
        if not dry and isinstance(res.get("forums"), list):
            shared_ctx["tieba_forums"] = res["forums"]
            shared_ctx["tieba_shielded"] = res.get("shielded") or []
        return res

    if name == "ikuuu":
        import cookie_util
        from ikuuu import run as ikuuu_run
        preferred = state.get("ikuuu_last_domain") or cookies.get("ikuuu_domain")
        return ikuuu_run(
            domains=tcfg.get("domains"),
            preferred_domain=preferred,
            dry=dry,
            lazy_cookie_loader=cookie_util.load_ikuuu_for_domain,
            manual_cookie_loader=cookie_util.load_ikuuu_manual,
        )

    if name == "tieba_like":
        from tieba_like import run as like_run
        return like_run(
            cookies.get("tieba"),
            cfg=tcfg,
            state=state,
            save_state_cb=save_cb,
            dry=dry,
            preloaded_forums=shared_ctx.get("tieba_forums"),
            skip_forums=shared_ctx.get("tieba_shielded"),
        )

    return {"ok": False, "auth_fail": False, "msg": "未知任务：%s" % name}


def cmd_check(cfg):
    import cookie_util
    today = datetime.date.today().isoformat()
    state = load_state(today)
    ikuuu_domains = ((cfg["tasks"].get("ikuuu")) or {}).get("domains")
    cookies = cookie_util.load(
        ikuuu_domains=ikuuu_domains,
        preferred_ikuuu_domain=state.get("ikuuu_last_domain") or None,
        lazy_ikuuu=True,
    )
    sources = cookies.get("sources") or {}
    lines = []
    for name in ("bilibili", "tieba_sign", "ikuuu"):
        if not ((cfg["tasks"].get(name)) or {}).get("enabled", True):
            continue
        r = _execute_task(name, cfg, cookies, state, None, dry=True)
        if name == "ikuuu":
            src = r.get("source") or "none"
            if src != "none" and r.get("domain"):
                src = "%s(%s)" % (src, r["domain"])
        elif name == "tieba_sign":
            src = sources.get("tieba", "none")
        else:
            src = sources.get(name, "none")
        lines.append("%s [%s]：%s" % (TASK_LABELS[name], src, r.get("msg", "")))

    if ((cfg["tasks"].get("tieba_like")) or {}).get("enabled", True):
        ok_tb = bool(cookies.get("tieba"))
        src = sources.get("tieba", "none")
        lines.append(
            "贴吧点赞 [%s]：%s"
            % (src, "前置就绪（复用贴吧 Cookie）" if ok_tb else "未取到贴吧 Cookie")
        )
    out = "\n".join(lines)
    print(out)
    write_log(["[check] " + ln for ln in lines])


def cmd_status(cfg):
    today = datetime.date.today().isoformat()
    state = load_state(today)
    print("日期：%s" % today)
    for name in TASK_ORDER:
        enabled = ((cfg["tasks"].get(name)) or {}).get("enabled", True)
        rec = state["tasks"].get(name) or {}
        st = rec.get("status", "pending")
        msg = rec.get("msg", "")
        tag = "" if enabled else " [已禁用]"
        print("- %s%s：%s%s" % (TASK_LABELS[name], tag, st, ("｜" + msg) if msg else ""))
    liked_today = len((state.get("like") or {}).get(today) or {})
    cooled = len(state.get("like_cooldown") or {})
    last_dom = state.get("ikuuu_last_domain") or "-"
    print("今日点赞记录：%d 个吧｜冷却中贴吧：%d 个｜ikuuu 上次成功域名：%s" % (liked_today, cooled, last_dom))


def cmd_like_dry(cfg):
    import cookie_util
    cookies = cookie_util.load(lazy_ikuuu=True)
    state = load_state(datetime.date.today().isoformat())
    r = _execute_task("tieba_like", cfg, cookies, state, None, dry=True)
    for item in r.get("dry_items") or []:
        print(item)
    print("贴吧点赞（dry）：%s" % r.get("msg", ""))


def cmd_run(cfg, only=None, force=False, retry_only=False, jitter=False):
    cleanup_logs(cfg.get("log_keep_days", 3))

    # 1. 不加锁快速预判：若当前无待执行任务，直接毫秒级退出（避免空睡 jitter）
    pre_now = datetime.datetime.now()
    pre_state = load_state(pre_now.date().isoformat())
    pre_to_run, pre_midnight = _select_tasks_to_run(
        cfg, pre_state, pre_now, only=only, force=force, retry_only=retry_only
    )
    if not pre_to_run:
        if pre_midnight:
            msg = "当前处于 00:00–00:59 贴吧避峰时段且无其他待执行任务，本次跳过。"
        else:
            msg = "今日所有启用任务已完成（或处于鉴权失效跳过补跑），本次跳过。"
        print(msg)
        write_log([msg])
        return

    # 2. 随机启动抖动（仅在确有待跑任务且未传 --force 时生效，且不占文件锁）
    if jitter and not force:
        max_sec = max(0, int(cfg.get("jitter_minutes", 20))) * 60
        if max_sec > 0:
            time.sleep(random.randint(0, max_sec))

    # 3. 睡醒后获取单实例文件锁，防止 RunAtLoad 与定时补跑并发
    lock_fp = open(LOCK_PATH, "w", encoding="utf-8")
    try:
        fcntl.flock(lock_fp.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        msg = "检测到已有签到进程正在运行，本次跳过。"
        print(msg)
        write_log([msg])
        lock_fp.close()
        return

    try:
        # 4. 睡醒加锁后强制重算 now 与 today，彻底规避跨天与并发状态错乱
        now = datetime.datetime.now()
        today = now.date().isoformat()
        state = load_state(today)
        save_cb = lambda: save_json_atomic(STATE_PATH, state)

        to_run, skipped_midnight = _select_tasks_to_run(
            cfg, state, now, only=only, force=force, retry_only=retry_only
        )
        if skipped_midnight:
            skip_msg = "当前处于 00:00–00:59 贴吧避峰时段，暂缓：%s" % "、".join(
                TASK_LABELS[n] for n in skipped_midnight
            )
            print(skip_msg)
            write_log([skip_msg])

        if not to_run:
            msg = "今日所有启用任务已完成（或已避峰/鉴权失效跳过），本次跳过。"
            print(msg)
            write_log([msg])
            return

        # 5. 唤醒后轻量联网探测（超时仅记录告警并放行，由各任务重试逻辑承接）
        if not wait_for_network(max_wait=30, interval=2):
            warn = "网络就绪探测超时（30s），仍继续尝试执行各任务。"
            print(warn)
            write_log([warn])

        import cookie_util
        ikuuu_domains = ((cfg["tasks"].get("ikuuu")) or {}).get("domains")
        cookies = cookie_util.load(
            ikuuu_domains=ikuuu_domains,
            preferred_ikuuu_domain=state.get("ikuuu_last_domain") or None,
            lazy_ikuuu=True,
        )

        brief_parts = []
        fail_parts = []
        fail_records = []
        shared_ctx = {}

        for name in to_run:
            r = _execute_task(name, cfg, cookies, state, save_cb, shared_ctx=shared_ctx, dry=False)
            ok = bool(r.get("ok"))
            auth_fail = bool(r.get("auth_fail"))
            msg = r.get("msg", "")
            label = TASK_LABELS[name]

            if ok:
                status = STATUS_DONE
                brief_parts.append("%s✓" % label)
                if name == "ikuuu" and r.get("domain"):
                    state["ikuuu_last_domain"] = r["domain"]
            elif auth_fail:
                status = STATUS_AUTH
                brief_parts.append("%s✗(过期)" % label)
                fail_parts.append("%s：%s" % (label, msg))
                fail_records.append((name, status, msg))
            else:
                status = STATUS_RETRYABLE
                brief_parts.append("%s✗" % label)
                fail_parts.append("%s：%s" % (label, msg))
                fail_records.append((name, status, msg))

            rec = {"status": status, "msg": msg, "updated_at": datetime.datetime.now().strftime("%H:%M:%S")}
            if r.get("domain"):
                rec["domain"] = r["domain"]
            state["tasks"][name] = rec
            save_cb()

            # 每完成一个任务立即落日志，保证时间戳准确且中断不丢日志
            line = "%s：%s" % (label, msg)
            print(line)
            write_log([line])

        summary = " ".join(brief_parts)
        if fail_parts:
            sig = _fail_notify_signature(today, fail_records)
            if state.get("last_fail_notify_sig") != sig:
                notify("每日签到有异常", _short_fail_notice(fail_parts, today), subtitle=summary)
                state["last_fail_notify_sig"] = sig
                save_cb()
        elif cfg.get("notify_on_success", True):
            notify("每日签到完成", summary)
    finally:
        try:
            fcntl.flock(lock_fp.fileno(), fcntl.LOCK_UN)
        except Exception:
            pass
        lock_fp.close()


def _parse_args(argv):
    """兼容所有历史与新版调用方式：
    - checkin.py --jitter run --retry-only（原双 plist 传参顺序）
    - checkin.py run --jitter --retry-only
    - checkin.py --check / --force / --only / --jitter（无子命令旧式用法）
    - checkin.py check / status / like --dry
    """
    jitter_flag = False
    rest = []
    for token in argv:
        if token == "--jitter":
            jitter_flag = True
        else:
            rest.append(token)

    if not rest or rest[0].startswith("-"):
        legacy = argparse.ArgumentParser(add_help=True)
        legacy.add_argument("--check", action="store_true", help="只验证登录，不签到")
        legacy.add_argument("--force", action="store_true", help="忽略今日已完成")
        legacy.add_argument("--only", default="", help="仅运行指定任务，逗号分隔")
        legacy.add_argument("--retry-only", action="store_true", help="补跑模式：跳过已完成与鉴权失效任务")
        ns = legacy.parse_args(rest)
        ns.cmd = "check" if ns.check else "run"
        ns.jitter = jitter_flag
        return ns

    ap = argparse.ArgumentParser(prog="checkin.py")
    sub = ap.add_subparsers(dest="cmd")

    p_run = sub.add_parser("run", help="执行启用任务")
    p_run.add_argument("--only", default="", help="仅运行指定任务，逗号分隔（bilibili,tieba_sign,ikuuu,tieba_like）")
    p_run.add_argument("--force", action="store_true", help="忽略今日已完成标记，强制重跑")
    p_run.add_argument("--retry-only", action="store_true", help="补跑模式：跳过已完成与鉴权失效任务")

    sub.add_parser("check", help="校验各站登录态")
    sub.add_parser("status", help="查看今日各任务状态")

    p_like = sub.add_parser("like", help="贴吧点赞工具")
    p_like.add_argument("--dry", action="store_true", help="只预览候选帖，不发送点赞请求")

    ns = ap.parse_args(rest)
    ns.jitter = jitter_flag
    return ns


def main():
    args = _parse_args(sys.argv[1:])
    cfg = load_config()

    if args.cmd == "check":
        cmd_check(cfg)
    elif args.cmd == "status":
        cmd_status(cfg)
    elif args.cmd == "like":
        if getattr(args, "dry", False):
            cmd_like_dry(cfg)
        else:
            cmd_run(cfg, only="tieba_like", force=False, retry_only=False, jitter=False)
    else:
        cmd_run(
            cfg,
            only=getattr(args, "only", ""),
            force=getattr(args, "force", False),
            retry_only=getattr(args, "retry_only", False),
            jitter=getattr(args, "jitter", False),
        )


if __name__ == "__main__":
    main()
