# -*- coding: utf-8 -*-
"""离线单元测试：不依赖网络与 Chrome 钥匙串，验证核心逻辑与回归边界。"""
import datetime
import unittest
import urllib.parse

import checkin
import cookie_util
import ikuuu
import tieba
import tieba_like


class TestCheckinCore(unittest.TestCase):
    def test_parse_args_compatibility(self):
        cases = [
            (["--jitter", "run"], "run", True, False),
            (["--jitter", "run", "--retry-only"], "run", True, True),
            (["run", "--jitter"], "run", True, False),
            (["run", "--jitter", "--retry-only"], "run", True, True),
            (["--jitter"], "run", True, False),
            (["--check"], "check", False, False),
            (["check"], "check", False, False),
            (["status"], "status", False, False),
            (["like", "--dry"], "like", False, False),
        ]
        for argv, exp_cmd, exp_jitter, exp_retry in cases:
            with self.subTest(argv=argv):
                ns = checkin._parse_args(argv)
                self.assertEqual(ns.cmd, exp_cmd)
                self.assertEqual(ns.jitter, exp_jitter)
                self.assertEqual(getattr(ns, "retry_only", False), exp_retry)

    def test_chinese_referer_latin1_safe(self):
        for kw in ("测试吧", "皇家马德里", "中国人口", "macbook"):
            ref = tieba.WEB + "/f?kw=" + urllib.parse.quote(kw, safe="")
            encoded = ref.encode("latin-1")
            self.assertTrue(len(encoded) > 0)

    def test_extract_msign_signed_defensive(self):
        fids, kws = tieba._extract_msign_signed({
            "info": [
                {"forum_id": 1001, "forum_name": "已签吧A", "signed": "1"},
                {"forum_id": "1002", "forum_name": "未签吧B", "signed": "0"},
                {"forum_id": 1003, "forum_name": "旧已签C", "error": {"errno": "160002"}},
                {"forum_id": 1004, "forum_name": "无标志D"},
            ]
        })
        self.assertEqual(fids, {"1001", "1003"})
        self.assertEqual(kws, {"已签吧A", "旧已签C"})

        empty_fids, empty_kws = tieba._extract_msign_signed({"info": "unexpected"})
        self.assertEqual(empty_fids, set())
        self.assertEqual(empty_kws, set())

    def test_avoid_tieba_midnight_selection(self):
        cfg = {
            "tasks": {
                "bilibili": {"enabled": True},
                "tieba_sign": {"enabled": True},
                "ikuuu": {"enabled": True},
                "tieba_like": {"enabled": True},
            },
            "avoid_tieba_midnight": True,
        }
        st = {"date": "2027-01-01", "tasks": {}}

        t_mid, s_mid = checkin._select_tasks_to_run(
            cfg, st, datetime.datetime(2027, 1, 1, 0, 15)
        )
        self.assertEqual(t_mid, ["bilibili", "ikuuu"])
        self.assertEqual(s_mid, ["tieba_sign", "tieba_like"])

        t_day, s_day = checkin._select_tasks_to_run(
            cfg, st, datetime.datetime(2027, 1, 1, 7, 15)
        )
        self.assertEqual(t_day, ["bilibili", "tieba_sign", "ikuuu", "tieba_like"])
        self.assertEqual(s_day, [])

        t_force, s_force = checkin._select_tasks_to_run(
            cfg, st, datetime.datetime(2027, 1, 1, 0, 15), force=True
        )
        self.assertEqual(t_force, ["bilibili", "tieba_sign", "ikuuu", "tieba_like"])
        self.assertEqual(s_force, [])

    def test_fail_notify_signature_daily_scope(self):
        sig1 = checkin._fail_notify_signature("2027-01-01", [("tieba_like", "retryable_fail", "失败A")])
        sig2 = checkin._fail_notify_signature("2027-01-01", [("tieba_like", "retryable_fail", "失败A")])
        sig3 = checkin._fail_notify_signature("2027-01-02", [("tieba_like", "retryable_fail", "失败A")])
        self.assertEqual(sig1, sig2)
        self.assertNotEqual(sig1, sig3)

    def test_manual_cookie_placeholder_filter(self):
        self.assertFalse(cookie_util._is_valid_manual_cookie("BDUSS=在这里粘贴你的; STOKEN=在这里粘贴你的"))
        self.assertFalse(cookie_util._is_valid_manual_cookie(""))
        self.assertTrue(cookie_util._is_valid_manual_cookie("BDUSS=abc123; STOKEN=xyz456"))

    def test_ikuuu_lazy_failover(self):
        calls = []

        def fake_loader(dom):
            calls.append(dom)
            return {"domain": dom, "cookie": "uid=1; key=abc", "source": "chrome"}

        orig_check = ikuuu._check_user_page
        orig_post = ikuuu._post_checkin
        try:
            ikuuu._check_user_page = lambda d, c: (
                d == "ikuuu.one",
                "ok" if d == "ikuuu.one" else "network",
                "ok" if d == "ikuuu.one" else "fail",
            )
            ikuuu._post_checkin = lambda d, c: {
                "ok": True,
                "auth_fail": False,
                "retry_next": False,
                "domain": d,
                "msg": "签到成功",
            }
            res = ikuuu.run(
                domains=["ikuuu.top", "ikuuu.one", "ikuuu.pw"],
                preferred_domain="ikuuu.top",
                lazy_cookie_loader=fake_loader,
            )
            self.assertTrue(res["ok"])
            self.assertEqual(res["domain"], "ikuuu.one")
            self.assertEqual(calls, ["ikuuu.top", "ikuuu.one"])
        finally:
            ikuuu._check_user_page = orig_check
            ikuuu._post_checkin = orig_post

    def test_tieba_like_hints_classification(self):
        kind1, _, _ = tieba_like._classify_agree_result(
            {"error_code": "110000", "error_msg": "您已经点过赞了"}
        )
        self.assertEqual(kind1, "already")
        self.assertTrue(
            any(h in "抱歉，该吧神秘升级中，暂不开放" for h in tieba_like.COOLDOWN_HINTS)
        )


if __name__ == "__main__":
    unittest.main()
