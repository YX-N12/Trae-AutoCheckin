import importlib.util
import io
import json
import os
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]


def load_module(name, filename):
    spec = importlib.util.spec_from_file_location(name, ROOT / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


CHECKIN = load_module("trae_checkin", "trae_checkin.py")
MONITOR = load_module("trae_credit_monitor", "trae_credit_monitor.py")


class TraeAlreadyCheckedInTests(unittest.TestCase):
    def test_claim_with_retry_treats_9004_as_already(self):
        with patch.object(
            CHECKIN, "claim", return_value=(200, 9004, "device already", None)
        ) as claim:
            ok, code, msg, points = CHECKIN.claim_with_retry(
                {"accessToken": "token", "deviceId": "device", "refreshToken": "refresh"},
                {},
            )
        self.assertFalse(ok)
        self.assertEqual(9004, code)
        self.assertEqual("device already", msg)
        self.assertIsNone(points)
        self.assertEqual(1, claim.call_count)

    def test_claim_with_retry_treats_9095_as_already(self):
        with patch.object(
            CHECKIN, "claim", return_value=(200, 9095, "already checked in", None)
        ) as claim:
            ok, code, msg, points = CHECKIN.claim_with_retry(
                {"accessToken": "token", "deviceId": "device", "refreshToken": "refresh"},
                {},
            )
        self.assertFalse(ok)
        self.assertEqual(9095, code)
        self.assertIsNone(points)
        self.assertEqual(1, claim.call_count)

    def test_claim_9074_is_single_attempt_even_with_legacy_env(self):
        with patch.dict(os.environ, {"CLAIM_TRIES": "5"}), patch.object(
            CHECKIN, "claim", return_value=(200, 9074, "too many", None)
        ) as claim:
            with redirect_stdout(io.StringIO()):
                ok, code, msg, points = CHECKIN.claim_with_retry(
                    {"accessToken": "token", "deviceId": "device", "refreshToken": "refresh"},
                    {},
                )
        self.assertFalse(ok)
        self.assertEqual(9074, code)
        self.assertEqual("too many", msg)
        self.assertIsNone(points)
        self.assertEqual(1, claim.call_count)

    def test_checkin_account_reports_9004_as_signed(self):
        account = {"accessToken": "token", "deviceId": "device", "name": "tester"}
        with patch.object(CHECKIN, "device_id_for", return_value="device"), \
                patch.object(CHECKIN, "status_of", return_value=(False, 0, True, 0, "{}")), \
                patch.object(CHECKIN, "claim_with_retry", return_value=(False, 9004, "already", None)), \
                patch.object(CHECKIN, "credits_summary", return_value=250):
            with redirect_stdout(io.StringIO()):
                result = CHECKIN.checkin_account(account, {})
        self.assertEqual("已签到", result["status"])
        self.assertEqual("☑️", result["icon"])
        self.assertIn("9004", result["detail"])

    def test_checkin_account_reports_9095_as_signed(self):
        account = {"accessToken": "token", "deviceId": "device", "name": "tester"}
        with patch.object(CHECKIN, "device_id_for", return_value="device"), \
                patch.object(CHECKIN, "status_of", return_value=(False, 0, True, 0, "{}")), \
                patch.object(CHECKIN, "claim_with_retry", return_value=(False, 9095, "already", None)), \
                patch.object(CHECKIN, "credits_summary", return_value=250):
            with redirect_stdout(io.StringIO()):
                result = CHECKIN.checkin_account(account, {})
        self.assertEqual("已签到", result["status"])
        self.assertEqual("☑️", result["icon"])
        self.assertIn("9095", result["detail"])


class TraeRewardCreditsTests(unittest.TestCase):
    def test_positive_credits_is_used(self):
        self.assertEqual(100, CHECKIN.reward_credits({
            "credits": 100,
            "extra_credits": 80,
        }))

    def test_extra_credits_is_used_when_credits_is_zero(self):
        self.assertEqual(80, CHECKIN.reward_credits({
            "credits": 0,
            "extra_credits": 80,
        }))

    def test_parallel_fields_are_never_summed(self):
        self.assertEqual(100, CHECKIN.reward_credits({
            "credits": 100,
            "extra_credits": 100,
        }))

    def test_missing_string_bool_and_invalid_values_are_ignored(self):
        cases = [
            ({}, 0),
            ({"credits": "100"}, 0),
            ({"credits": 0, "extra_credits": "80"}, 0),
            ({"credits": True, "extra_credits": 80}, 80),
            ({"credits": None, "extra_credits": []}, 0),
        ]
        for payload, expected in cases:
            with self.subTest(payload=payload):
                self.assertEqual(expected, CHECKIN.reward_credits(payload))

    def test_negative_values_are_not_reported(self):
        self.assertEqual(80, CHECKIN.reward_credits({
            "credits": -10,
            "extra_credits": 80,
        }))
        self.assertEqual(0, CHECKIN.reward_credits({
            "credits": -10,
            "extra_credits": -20,
        }))

    def test_status_of_uses_unified_reward_value(self):
        response = {
            "code": 0,
            "checked_in": False,
            "enable": True,
            "credits": 0,
            "extra_credits": 75,
        }
        with patch.object(CHECKIN, "_post", return_value=(200, json.dumps(response))):
            checked_in, credits, enable, code, _ = CHECKIN.status_of("token", "device")
        self.assertFalse(checked_in)
        self.assertEqual(75, credits)
        self.assertTrue(enable)
        self.assertEqual(0, code)

    def test_fresh_checkin_device_ids_are_16_digits(self):
        values = {CHECKIN.fresh_checkin_device_id() for _ in range(20)}
        self.assertGreater(len(values), 1)
        for value in values:
            self.assertEqual(16, len(value))
            self.assertTrue(value.isdigit())
            self.assertNotEqual("0", value[0])

    def test_status_and_claim_send_empty_json_body(self):
        with patch.object(
            CHECKIN, "_post", return_value=(200, '{"code":0,"checked_in":false,"enable":true}')
        ) as post:
            CHECKIN.status_of("token", "1234567890123456")
        self.assertEqual("{}", post.call_args.args[2])
        self.assertEqual("1234567890123456", post.call_args.args[1]["x-device-id"])

        with patch.object(
            CHECKIN, "_post", return_value=(200, '{"code":0,"data":{"points":10}}')
        ) as post:
            CHECKIN.claim("token", "1234567890123456")
        self.assertEqual("{}", post.call_args.args[2])
        self.assertEqual("1234567890123456", post.call_args.args[1]["x-device-id"])

    def test_checkin_reuses_one_temporary_device_without_replacing_login_device(self):
        account = {
            "accessToken": "token",
            "deviceId": "login-device",
            "refreshToken": "refresh",
            "name": "tester",
        }
        with patch.object(CHECKIN, "device_id_for", return_value="login-device"), \
                patch.object(CHECKIN, "fresh_checkin_device_id", return_value="1234567890123456"), \
                patch.object(
                    CHECKIN,
                    "status_of",
                    side_effect=[
                        (False, 0, True, 0, "{}"),
                        (True, 10, True, 0, "{}"),
                    ],
                ) as status, \
                patch.object(
                    CHECKIN, "claim_with_retry", return_value=(True, 0, "ok", 10)
                ) as claim, \
                patch.object(CHECKIN, "credits_summary", return_value=10):
            with redirect_stdout(io.StringIO()):
                result = CHECKIN.checkin_account(account, {})

        self.assertEqual("签到成功", result["status"])
        self.assertEqual("login-device", account["deviceId"])
        self.assertEqual(
            [("token", "1234567890123456"), ("token", "1234567890123456")],
            [call.args for call in status.call_args_list],
        )
        claim.assert_called_once_with(account, {}, "1234567890123456")

    def test_report_uses_selected_reward_value(self):
        account = {
            "accessToken": "token",
            "deviceId": "device",
            "name": "tester",
        }
        with patch.object(CHECKIN, "device_id_for", return_value="device"), \
                patch.object(CHECKIN, "status_of", return_value=(True, 75, True, 0, "{}")), \
                patch.object(CHECKIN, "credits_summary", return_value=None):
            with redirect_stdout(io.StringIO()):
                result = CHECKIN.checkin_account(account, {})
        self.assertEqual("已签到", result["status"])
        self.assertEqual(75, result["credits"])
        self.assertIn("积分 75", result["detail"])


class TraeEntitlementPackTests(unittest.TestCase):
    def test_skips_exhausted_packs_and_reports_earliest_remaining(self):
        payload = {
            "data": {
                "user_entitlement_pack_list": [
                    {
                        "expire_time": "2026-11-02 00:00:00",
                        "entitlement_base_info": {"quota": {"credits_limit": 100}},
                        "usage": {"credits_amount": 40},
                    },
                    {
                        "expire_time": "2026-10-30 00:00:00",
                        "quota": {"credits_limit": 50},
                        "usage": {"credits_amount": 50},
                    },
                    {
                        "expire_time": "2026-11-01 00:00:00",
                        "quota": {"credits_limit": 200},
                        "usage": {"credits_amount": 10},
                    },
                ]
            }
        }
        packs = MONITOR.parse_entitlement_packs(payload)
        self.assertEqual(2, len(packs))
        self.assertEqual("2026-11-01 00:00:00", packs[0]["expire_time"])
        self.assertEqual(190.0, packs[0]["remaining"])
        self.assertEqual(60.0, packs[1]["remaining"])

    def test_accepts_root_level_pack_list(self):
        payload = {
            "user_entitlement_pack_list": [
                {
                    "expire_time": 1761955200000,
                    "quota": {"credits_limit": 10},
                    "usage": {"credits_amount": 3},
                }
            ]
        }
        packs = MONITOR.parse_entitlement_packs(payload)
        self.assertEqual(1, len(packs))
        self.assertEqual(7.0, packs[0]["remaining"])

    def test_falls_back_to_root_list_when_data_is_present(self):
        payload = {
            "data": {},
            "user_entitlement_pack_list": [
                {
                    "expire_time": "2026-11-01 00:00:00",
                    "quota": {"credits_limit": 20},
                    "usage": {"credits_amount": 5},
                }
            ],
        }
        packs = MONITOR.parse_entitlement_packs(payload)
        self.assertEqual(1, len(packs))
        self.assertEqual(15.0, packs[0]["remaining"])

    def test_missing_pack_list_is_empty(self):
        self.assertEqual([], MONITOR.parse_entitlement_packs({"data": {}}))
        self.assertEqual([], MONITOR.parse_entitlement_packs({}))


class TraePickBatchTests(unittest.TestCase):
    """TRAE_BATCH=<数字> 分支必须受数量约束，且非法值不得抛错。"""

    def _pick(self, value, pending, peak=False):
        with patch.dict("os.environ", {"TRAE_BATCH": value}, clear=False), \
                patch.object(CHECKIN, "in_peak_hour", return_value=peak), \
                patch.object(CHECKIN, "bj_now", return_value=time.gmtime(0)):
            return CHECKIN.pick_batch(pending)

    def test_batch_two_returns_two(self):
        self.assertEqual(["a", "b"], self._pick("2", ["a", "b", "c", "d"]))

    def test_batch_one_returns_one(self):
        self.assertEqual(["a"], self._pick("1", ["a", "b", "c"]))

    def test_batch_larger_than_pending_is_capped(self):
        self.assertEqual(["a", "b", "c"], self._pick("9", ["a", "b", "c"]))

    def test_invalid_value_falls_back_to_one(self):
        self.assertEqual(["a"], self._pick("abc", ["a", "b", "c"]))

    def test_all_returns_everything(self):
        self.assertEqual(["a", "b", "c"], self._pick("all", ["a", "b", "c"]))

    def test_peak_hour_returns_everything(self):
        self.assertEqual(["a", "b", "c"], self._pick("1", ["a", "b", "c"], peak=True))

    def test_rotation_uses_beijing_hour(self):
        with patch.dict("os.environ", {"TRAE_BATCH": "1"}, clear=False), \
                patch.object(CHECKIN, "in_peak_hour", return_value=False), \
                patch.object(CHECKIN, "bj_now", return_value=time.gmtime(2 * 3600)):
            self.assertEqual(["c"], CHECKIN.pick_batch(["a", "b", "c", "d"]))

    def test_empty_pending_is_empty(self):
        self.assertEqual([], self._pick("2", []))


class TraeTelegramPushTests(unittest.TestCase):
    class Response:
        def __init__(self, payload):
            self.payload = payload

        def read(self):
            return json.dumps(self.payload).encode("utf-8")

    def test_unconfigured_skips_request(self):
        with patch.object(CHECKIN, "TG_BOT_TOKEN", ""), \
                patch.object(CHECKIN, "TG_CHAT_ID", ""), \
                patch.object(CHECKIN.urllib.request, "urlopen") as urlopen:
            self.assertFalse(CHECKIN.notify_telegram("title", "body"))
        urlopen.assert_not_called()

    def test_success_posts_truncated_body(self):
        with patch.object(CHECKIN, "TG_BOT_TOKEN", "bot-token"), \
                patch.object(CHECKIN, "TG_CHAT_ID", "chat-id"), \
                patch.object(
                    CHECKIN.urllib.request, "urlopen",
                    return_value=self.Response({"ok": True}),
                ) as urlopen:
            self.assertTrue(CHECKIN.notify_telegram("title", "x" * 5000))
        request = urlopen.call_args.args[0]
        self.assertTrue(request.full_url.endswith("/botbot-token/sendMessage"))
        payload = json.loads(request.data.decode("utf-8"))
        self.assertEqual("chat-id", payload["chat_id"])
        self.assertEqual(4000, len(payload["text"]))
        self.assertTrue(payload["disable_web_page_preview"])

    def test_failed_response_returns_false(self):
        with patch.object(CHECKIN, "TG_BOT_TOKEN", "bot-token"), \
                patch.object(CHECKIN, "TG_CHAT_ID", "chat-id"), \
                patch.object(
                    CHECKIN.urllib.request, "urlopen",
                    return_value=self.Response({"ok": False}),
                ):
            self.assertFalse(CHECKIN.notify_telegram("title", "body"))

    def test_exception_does_not_leak_bot_token(self):
        output = io.StringIO()
        with patch.object(CHECKIN, "TG_BOT_TOKEN", "secret-bot-token"), \
                patch.object(CHECKIN, "TG_CHAT_ID", "chat-id"), \
                patch.object(
                    CHECKIN.urllib.request, "urlopen",
                    side_effect=RuntimeError("secret-bot-token"),
                ), redirect_stdout(output):
            self.assertFalse(CHECKIN.notify_telegram("title", "body"))
        self.assertNotIn("secret-bot-token", output.getvalue())
        self.assertIn("RuntimeError", output.getvalue())


class TraeDeviceFallbackAndModeTests(unittest.TestCase):
    def test_device_id_for_falls_back_to_env_trae_device_id(self):
        account = {"uid": "u1"}
        with patch.dict(os.environ, {"TRAE_DEVICE_ID": "7600123456789012"}, clear=False):
            self.assertEqual("7600123456789012", CHECKIN.device_id_for(account))

    def test_device_id_for_prefers_real_and_manual_over_env(self):
        with patch.dict(os.environ, {"TRAE_DEVICE_ID": "7600123456789012"}, clear=False):
            self.assertEqual(
                "1111111111111111",
                CHECKIN.device_id_for({"uid": "u1", "_realDid": "1111111111111111"}, "2222222222222222"),
            )
            self.assertEqual(
                "2222222222222222",
                CHECKIN.device_id_for({"uid": "u1"}, "2222222222222222"),
            )

    def test_device_keys_for_falls_back_to_env_trae_device_id(self):
        env = {
            "TRAE_DEVICE_KEY_PEM": "FAKE_PRIV",
            "TRAE_DEVICE_PUB_PEM": "FAKE_PUB",
            "TRAE_DEVICE_ID": "7600123456789012",
            "TRAE_MACHINE_ID": "machine-1",
        }
        with patch.dict(os.environ, env, clear=False), \
                patch.object(CHECKIN, "local_device_keys", return_value=None):
            keys = CHECKIN.device_keys_for({"uid": "u1"})
        self.assertEqual("7600123456789012", keys["deviceId"])
        self.assertEqual("FAKE_PRIV", keys["privateKeyPem"])
        self.assertEqual("FAKE_PUB", keys["publicKeyPem"])
        self.assertEqual("machine-1", keys["machineId"])

    def test_real_first_prefers_configured_real_device_and_prevents_same_round_reuse(self):
        acc1 = {"uid": "u1", "_name": "账号1"}
        acc2 = {"uid": "u2", "_name": "账号2"}
        used = set()
        env = {
            "TRAE_DEVICE_ID": "7600123456789012",
            "TRAE_CHECKIN_DEVICE_MODE": "real_first",
        }
        empty_state = {"date": CHECKIN.today_str(), "done": {}, "cooldown": {}, "rate_hits": {}}
        with patch.dict(os.environ, env, clear=False), \
                patch.object(CHECKIN, "fresh_checkin_device_id", return_value="9999888877776666"):
            d1, src1 = CHECKIN.pick_checkin_device_id(acc1, used_devices=used, state=empty_state)
            d2, src2 = CHECKIN.pick_checkin_device_id(acc2, used_devices=used, state=empty_state)
        self.assertEqual("7600123456789012", d1)
        self.assertEqual("real", src1)
        self.assertEqual("9999888877776666", d2)
        self.assertIn("防复用", src2)
        self.assertNotEqual(d1, d2)

    def test_real_first_alternates_to_temp_after_9074_rate_hits(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            state_file = os.path.join(tmpdir, "state.json")
            account = {
                "accessToken": "token",
                "refreshToken": "refresh",
                "uid": "u-alt",
                "name": "alt-tester",
                "_realDid": "7600123456789012",
            }
            env = {"TRAE_CHECKIN_DEVICE_MODE": "real_first"}
            with patch.dict(os.environ, env, clear=False), \
                    patch.object(CHECKIN, "STATE_FILE", state_file), \
                    patch.object(CHECKIN, "fresh_checkin_device_id", return_value="8888777766665555"), \
                    patch.object(CHECKIN, "status_of", return_value=(False, 0, True, 0, "{}")) as status_mock, \
                    patch.object(CHECKIN, "claim_with_retry", return_value=(False, 9074, "too many", None)) as claim_mock:
                # 第 1 轮：rate_hits=0 -> 使用真实设备号；遇 9074 后 rate_hits=1
                with redirect_stdout(io.StringIO()):
                    r1 = CHECKIN.checkin_account(dict(account), {})
                self.assertEqual("待重试", r1["status"])
                self.assertEqual(1, CHECKIN.rate_hits_of("u-alt"))

                # 第 2 轮：rate_hits=1（奇数）-> 交替降级到临时 16 位号；遇 9074 后 rate_hits=2
                with redirect_stdout(io.StringIO()):
                    r2 = CHECKIN.checkin_account(dict(account), {})
                self.assertEqual("待重试", r2["status"])
                self.assertEqual(2, CHECKIN.rate_hits_of("u-alt"))

                # 第 3 轮：rate_hits=2（偶数）-> 交替回到真实设备号
                with redirect_stdout(io.StringIO()):
                    r3 = CHECKIN.checkin_account(dict(account), {})
                self.assertEqual("待重试", r3["status"])
                self.assertEqual(3, CHECKIN.rate_hits_of("u-alt"))

            self.assertEqual(
                [
                    ("token", "7600123456789012"),
                    ("token", "8888777766665555"),
                    ("token", "7600123456789012"),
                ],
                [call.args for call in status_mock.call_args_list],
            )
            self.assertEqual(
                ["7600123456789012", "8888777766665555", "7600123456789012"],
                [call.args[2] for call in claim_mock.call_args_list],
            )

    def test_device_mode_real_and_temp_overrides(self):
        acc = {"uid": "u-mode", "_realDid": "7600123456789012"}
        hit_state = {"date": CHECKIN.today_str(), "done": {}, "cooldown": {}, "rate_hits": {"u-mode": 1}}

        with patch.dict(os.environ, {"TRAE_CHECKIN_DEVICE_MODE": "real"}, clear=False):
            did, src = CHECKIN.pick_checkin_device_id(acc, state=hit_state)
        self.assertEqual("7600123456789012", did)
        self.assertEqual("real", src)

        with patch.dict(os.environ, {"TRAE_CHECKIN_DEVICE_MODE": "temp"}, clear=False), \
                patch.object(CHECKIN, "fresh_checkin_device_id", return_value="1234123412341234"):
            did, src = CHECKIN.pick_checkin_device_id(acc, state=hit_state)
        self.assertEqual("1234123412341234", did)
        self.assertEqual("temp", src)


class TraeHeadersAndIconTests(unittest.TestCase):
    def test_ug_headers_normalizes_linux_to_windows_defaults(self):
        env = {"TRAE_DEVICE_TYPE": "", "TRAE_OS_VERSION": "", "TRAE_DEVICE_BRAND": ""}
        with patch.dict(os.environ, env, clear=False), \
                patch.object(CHECKIN.platform, "system", return_value="Linux"), \
                patch.object(CHECKIN.platform, "version", return_value="#1 SMP Ubuntu 6.8"):
            headers = CHECKIN.ug_headers("tok", "7600123456789012")
        self.assertEqual("Windows", headers["x-device-type"])
        self.assertEqual("10.0.19045", headers["x-os-version"])
        self.assertEqual("7600123456789012", headers["x-device-id"])

    def test_ug_headers_allows_env_override_for_device_type_and_os_version(self):
        env = {"TRAE_DEVICE_TYPE": "Darwin", "TRAE_OS_VERSION": "23.6.0"}
        with patch.dict(os.environ, env, clear=False), \
                patch.object(CHECKIN.platform, "system", return_value="Linux"), \
                patch.object(CHECKIN.platform, "version", return_value="#1 SMP Ubuntu"):
            headers = CHECKIN.ug_headers("tok", "7600123456789012")
        self.assertEqual("Darwin", headers["x-device-type"])
        self.assertEqual("23.6.0", headers["x-os-version"])

    def test_ug_headers_preserves_non_linux_platform_when_unoverridden(self):
        env = {"TRAE_DEVICE_TYPE": "", "TRAE_OS_VERSION": ""}
        with patch.dict(os.environ, env, clear=False), \
                patch.object(CHECKIN.platform, "system", return_value="Windows"), \
                patch.object(CHECKIN.platform, "version", return_value="10.0.22631"):
            headers = CHECKIN.ug_headers("tok", "7600123456789012")
        self.assertEqual("Windows", headers["x-device-type"])
        self.assertEqual("10.0.22631", headers["x-os-version"])

    def test_token_expired_and_missing_token_never_show_green_check_icon(self):
        with patch.object(CHECKIN, "ensure_token", return_value=(False, "refresh http=400 code=20101")), \
                redirect_stdout(io.StringIO()):
            r_expired = CHECKIN.checkin_account({"refreshToken": "rt", "name": "expired"}, {})
            r_missing = CHECKIN.checkin_account({"name": "empty"}, {})
        self.assertEqual("token失效", r_expired["status"])
        self.assertNotEqual("✅", r_expired["icon"])
        self.assertEqual("🔑", r_expired["icon"])
        self.assertEqual("无token", r_missing["status"])
        self.assertEqual("❌", r_missing["icon"])


class TraeExitCodeAndGitHubOutputTests(unittest.TestCase):
    def test_compute_exit_code_matrix(self):
        ok_res = [{"status": "签到成功"}, {"status": "已签到"}]
        rate_res = [{"status": "待重试"}]
        cooldown_res = [{"status": "冷却跳过"}]
        hard_res = [{"status": "token失效"}]

        self.assertEqual(0, CHECKIN.compute_exit_code(ok_res, fail_on_unchecked=False))
        self.assertEqual(0, CHECKIN.compute_exit_code(ok_res, fail_on_unchecked=True))
        self.assertEqual(0, CHECKIN.compute_exit_code(rate_res, fail_on_unchecked=False))
        self.assertEqual(1, CHECKIN.compute_exit_code(rate_res, fail_on_unchecked=True))
        self.assertEqual(0, CHECKIN.compute_exit_code(cooldown_res, fail_on_unchecked=False))
        self.assertEqual(1, CHECKIN.compute_exit_code(cooldown_res, fail_on_unchecked=True))
        self.assertEqual(1, CHECKIN.compute_exit_code(hard_res, fail_on_unchecked=False))
        self.assertEqual(1, CHECKIN.compute_exit_code(hard_res, fail_on_unchecked=True))

    def test_main_writes_github_summary_annotations_and_respects_fail_on_unchecked(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            summary_file = os.path.join(tmpdir, "summary.md")
            state_file = os.path.join(tmpdir, "state.json")
            # 构造一个处于冷却中的账号状态
            future = time.strftime("%Y-%m-%d %H:%M", time.localtime(time.time() + 15 * 60))
            with open(state_file, "w", encoding="utf-8") as fh:
                json.dump({
                    "date": CHECKIN.today_str(),
                    "done": {},
                    "cooldown": {"u-cool": future},
                    "rate_hits": {"u-cool": 1},
                }, fh)

            accounts = [
                {"uid": "u-cool", "_name": "冷却号", "accessToken": "tok1"},
                {"uid": "u-rate", "_name": "限流号", "accessToken": "tok2"},
            ]
            rate_result = {
                "name": "限流号", "uid": "u-rate", "icon": "⏳",
                "status": "待重试", "credits": "-",
                "detail": "参与用户太多(9074)", "_claimed": True,
            }
            env = {
                "GITHUB_STEP_SUMMARY": summary_file,
                "GITHUB_ACTIONS": "true",
                "TRAE_JITTER": "0",
                "TRAE_FAIL_ON_UNCHECKED": "1",
            }
            stdout = io.StringIO()
            with patch.dict(os.environ, env, clear=False), \
                    patch.object(CHECKIN, "STATE_FILE", state_file), \
                    patch.object(CHECKIN, "load_accounts", return_value=accounts), \
                    patch.object(CHECKIN, "load_cache", return_value={}), \
                    patch.object(CHECKIN, "checkin_account", return_value=rate_result), \
                    patch.object(CHECKIN, "push"), \
                    redirect_stdout(stdout):
                rc = CHECKIN.main()

            self.assertEqual(1, rc)
            out = stdout.getvalue()
            self.assertIn("::warning title=Trae Checkin 冷却跳过::冷却号(u-cool):", out)
            self.assertIn("::warning title=Trae Checkin 待重试::限流号(u-rate):", out)
            summary = Path(summary_file).read_text(encoding="utf-8")
            self.assertIn("| 账号 | UID | 状态 | 积分 | 详情 |", summary)
            self.assertIn("| 冷却号 | u-cool | ⏳ 冷却跳过 |", summary)
            self.assertIn("| 限流号 | u-rate | ⏳ 待重试 |", summary)
            self.assertIn("退出码：`1`", summary)

    def test_main_emits_error_annotation_and_exits_1_on_hard_failure(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            state_file = os.path.join(tmpdir, "state.json")
            accounts = [{"uid": "u-bad", "_name": "失效号", "refreshToken": "rt"}]
            hard_result = {
                "name": "失效号", "uid": "u-bad", "icon": "🔑",
                "status": "token失效", "credits": "-",
                "detail": "refresh http=400 code=20101", "_claimed": False,
            }
            env = {
                "GITHUB_ACTIONS": "true",
                "GITHUB_STEP_SUMMARY": "",
                "TRAE_JITTER": "0",
                "TRAE_FAIL_ON_UNCHECKED": "0",
            }
            stdout = io.StringIO()
            with patch.dict(os.environ, env, clear=False), \
                    patch.object(CHECKIN, "STATE_FILE", state_file), \
                    patch.object(CHECKIN, "load_accounts", return_value=accounts), \
                    patch.object(CHECKIN, "load_cache", return_value={}), \
                    patch.object(CHECKIN, "checkin_account", return_value=hard_result), \
                    patch.object(CHECKIN, "push"), \
                    redirect_stdout(stdout):
                rc = CHECKIN.main()
            self.assertEqual(1, rc)
            self.assertIn("::error title=Trae Checkin token失效::失效号(u-bad):", stdout.getvalue())

    def test_daily_workflow_schedule_and_env_defaults(self):
        workflow = (ROOT / ".github" / "workflows" / "daily.yml").read_text(encoding="utf-8")
        self.assertIn("cron: '17 16,18,20,22 * * *'", workflow)
        self.assertIn("cron: '17 1,4,7,10,13 * * *'", workflow)
        self.assertIn("TRAE_CONFIG: ${{ secrets.TRAE_CONFIG }}", workflow)
        self.assertIn("TRAE_DEVICE_TYPE: ${{ secrets.TRAE_DEVICE_TYPE }}", workflow)
        self.assertIn("TRAE_OS_VERSION: ${{ secrets.TRAE_OS_VERSION }}", workflow)
        self.assertIn("TRAE_COOLDOWN_MIN: ${{ secrets.TRAE_COOLDOWN_MIN || '20' }}", workflow)
        self.assertIn("TRAE_CHECKIN_DEVICE_MODE: ${{ secrets.TRAE_CHECKIN_DEVICE_MODE || 'real_first' }}", workflow)
        self.assertIn("TRAE_FAIL_ON_UNCHECKED: ${{ secrets.TRAE_FAIL_ON_UNCHECKED || '1' }}", workflow)
        self.assertNotIn("TRAE_ROTATE", workflow)
        self.assertIn("always()", workflow)


if __name__ == "__main__":
    unittest.main()
