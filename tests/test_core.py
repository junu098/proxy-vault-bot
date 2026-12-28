import asyncio
import base64
import gzip
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


class TestProxyVaultCore(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pv_unit_")
        self.prev_cwd = os.getcwd()
        self._saved_env = {k: os.environ.get(k) for k in ("TELEGRAM_BOT_TOKEN", "OWNER_ID")}
        os.chdir(self.tmp)
        os.environ.setdefault("TELEGRAM_BOT_TOKEN", "123456:FAKE_TOKEN_FOR_TEST_ABCDEFGHIJKL")
        os.environ.setdefault("OWNER_ID", "999999")

    def tearDown(self):
        os.chdir(self.prev_cwd)
        for k, v in self._saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_secret_redaction_including_tracebacks(self):
        import config
        out = config.redact_secrets(
            "https://api.telegram.org/bot123456:ABCDEFGHijklmnopQRSTuvwx1234/getMe socks5://alice:s3cr3t@1.2.3.4:1080"
        )
        self.assertNotIn("ABCDEFGH", out)
        self.assertNotIn("s3cr3t", out)
        self.assertIn("<REDACTED>", out)

        # Verify _RedactingFormatter also scrubs exception tracebacks on stdout
        import logging
        fmt = config._RedactingFormatter("%(message)s")
        try:
            raise RuntimeError("boom bot999999:ZZZZZZZZZZZZZZZZZZZZZZZZ socks5://u:pw99@8.8.8.8:1080")
        except RuntimeError:
            rec = logging.LogRecord("t", logging.ERROR, "", 0, "failed", (), sys.exc_info())
        formatted = fmt.format(rec)
        self.assertNotIn("ZZZZZZZZ", formatted)
        self.assertNotIn("pw99", formatted)
        self.assertIn("<REDACTED>", formatted)

    def test_parsers_and_bounded_base64(self):
        from sources_pkg import extract_auth_proxies, extract_proxies_from_text
        sep = extract_proxies_from_text("1.2.3.4 8080\n5.6.7.8|1080", "http")
        self.assertIn("http://1.2.3.4:8080", sep)
        self.assertIn("http://5.6.7.8:1080", sep)

        csv_out = extract_proxies_from_text("id,ip,port,protocol\n42,1.2.3.4,8080,socks5\n", "http")
        self.assertIn("socks5://1.2.3.4:8080", csv_out)

        auth = extract_auth_proxies("socks5://u1:p1@8.8.8.8:1080\n%23:139ms@9.9.9.9:8080")
        self.assertEqual(auth, ["socks5://u1:p1@8.8.8.8:1080"])

        # Fake comment/latency auth tags must NOT leak via USERPASS_AT_RE into full parser
        parsed_fake = extract_proxies_from_text("http://#:184ms@8.219.97.248:80\nhttp://%23:229ms@8.219.97.248:80", "http")
        self.assertEqual(parsed_fake, ["http://8.219.97.248:80"])

        # Double-encoded base64 must NOT recurse endlessly
        once = base64.b64encode(b"1.2.3.4:8080").decode()
        twice = base64.b64encode(once.encode()).decode()
        self.assertEqual(extract_proxies_from_text(once, "http"), ["http://1.2.3.4:8080"])
        self.assertEqual(extract_proxies_from_text(twice, "http"), [])

    def test_ssrf_resolver_blocks_cgnat_and_mapped(self):
        from sources_pkg import SafeDNSResolver
        r = SafeDNSResolver()

        async def _run():
            for bad in (
                "127.0.0.1", "169.254.169.254", "10.0.0.1", "100.64.0.1",
                "::ffff:100.64.0.1", "::ffff:127.0.0.1", "localhost", "metadata.google.internal",
            ):
                with self.assertRaises(OSError, msg=f"Should have blocked {bad}"):
                    await r.resolve(bad, 80)
            ok = await r.resolve("8.8.8.8", 443)
            self.assertEqual(ok[0]["host"], "8.8.8.8")

        asyncio.run(_run())

    def test_storage_stats_no_double_count_and_elite_cap_isolated(self):
        import config
        import storage
        db = storage.VaultDB(Path(self.tmp) / "test.db")
        try:
            day = config.utc_today_str()
            p_elite = {"proxy": "http://8.8.4.4:8080", "label": "ELITE-RESIDENTIAL", "proto": "https", "ip_country": "US", "anonymity": "elite", "ip_type": "residential", "capacity": "HIGH", "latency_ms": 300, "https_ok": True, "ip_score": 88}
            p_elite2 = {**p_elite, "proxy": "http://8.8.4.5:8080"}
            p_dc = {"proxy": "http://9.9.9.9:8080", "label": "ELITE-DATACENTER", "proto": "https", "ip_country": "US", "anonymity": "elite", "ip_type": "datacenter", "capacity": "HIGH", "latency_ms": 200, "https_ok": True, "ip_score": 50}

            # max_elite=1 caps ELITE-RESIDENTIAL, NOT ELITE-DATACENTER
            stored = db.upsert_proxies_batch(day, [p_elite, p_elite2, p_dc], max_total=100, max_elite=1)
            self.assertEqual(len(stored), 2)
            st = db.get_country_stat(day, "US")
            self.assertEqual(st["total"], 2)
            self.assertEqual(st["elite"], 1)
            self.assertFalse(st["done"])

            # Replacing an existing proxy MUST NOT double-count
            db.upsert_proxies_batch(day, [p_elite], max_total=100, max_elite=1)
            st2 = db.get_country_stat(day, "US")
            self.assertEqual(st2["total"], 2)
            self.assertEqual(st2["elite"], 1)

            # Recheck deletion updates country_stats accurately
            db.apply_recheck_results(["http://8.8.4.4:8080"], [], max_total=100)
            st3 = db.get_country_stat(day, "US")
            self.assertEqual(st3["total"], 1)
            self.assertEqual(st3["elite"], 0)

            # Clearing day resets country_stats too
            db.delete_proxies_day(day)
            st4 = db.get_country_stat(day, "US")
            self.assertEqual(st4["total"], 0)
        finally:
            db.close()

    def test_checker_classification_safety_and_dnsbl_cleanup(self):
        import checker_pkg
        from checker_pkg.reputation import DNSBL_ZONES
        self.assertNotIn("dnsbl.sorbs.net", DNSBL_ZONES)
        self.assertNotIn("b.barracudacentral.org", DNSBL_ZONES)
        self.assertEqual(checker_pkg._ip_of("http://1.2.3.4:pw@5.6.7.8:8080"), "5.6.7.8")
        self.assertIsNone(checker_pkg._valid_ip_str("access denied."))
        self.assertEqual(checker_pkg._connector_url("https://1.2.3.4:8443"), "http://1.2.3.4:8443")

        with self.assertRaises(ValueError):
            checker_pkg._safe_gunzip(gzip.compress(b"A" * 2048), max_bytes=1024)

        class FakeCountry:
            def get(self, _ip): return {"country": {"iso_code": "US"}}
        class UnknownASN:
            def get(self, _ip): return {"autonomous_system_organization": "Mystery LLC", "autonomous_system_number": 64500}
        class ComcastASN:
            def get(self, _ip): return {"autonomous_system_organization": "Comcast Cable Communications", "autonomous_system_number": 7922}

        self.assertEqual(checker_pkg._lookup_mmdb_sync("1.1.1.1", FakeCountry(), UnknownASN())["type"], "unverified")
        self.assertEqual(checker_pkg._lookup_mmdb_sync("1.1.1.1", FakeCountry(), ComcastASN())["type"], "residential")

    def test_admin_callback_guards(self):
        from bot_app.constants import PERM_DEAD_RE, clear_awaiting_flags, is_admin_callback
        for cb in ("src_prune_preview", "src_prune_confirm", "owner_retest_sources", "auth_menu", "auth_clear_yes", "adm_home", "send_files", "progress"):
            self.assertTrue(is_admin_callback(cb), cb)
        for cb in ("quick_best", "f_tier_menu", "pool_stats", "my_quota", "back_main"):
            self.assertFalse(is_admin_callback(cb), cb)
        self.assertIsNone(PERM_DEAD_RE.search("Timeout (4040ms)"))
        self.assertIsNotNone(PERM_DEAD_RE.search("HTTP 404 (permanent)"))
        ud = {"awaiting_limits": True, "f_tier": "BEST"}
        clear_awaiting_flags(ud)
        self.assertEqual(ud, {"f_tier": "BEST"})

    def test_deliver_and_commit_still_records_quota_if_edit_fails(self):
        from bot_app.context import AppContext
        from bot_app.delivery import deliver_and_commit
        import config

        class FakeMsg:
            reply_document = AsyncMock(return_value=None)

        class FakeQuery:
            message = FakeMsg()
            edit_message_text = AsyncMock(side_effect=RuntimeError("edit failed"))

        ctx = AppContext(settings=config.get_settings(), db=None, logger=config.setup_logging())
        proxies = [f"http://1.2.3.{i}:8080" for i in range(1, 35)]
        with patch("bot_app.delivery.fetch_proxies_with_channel_fallback", new=AsyncMock(return_value=(proxies, None, 2))), \
             patch("bot_app.delivery.record_user_usage") as mock_record:
            asyncio.run(deliver_and_commit(ctx, FakeQuery(), 123, False, 34, None, "BEST", None, "any", None))
        FakeMsg.reply_document.assert_awaited_once()
        mock_record.assert_called_once_with(123, 34, 2)

    def test_all_countries_done_ignores_max_elite(self):
        from worker_pkg import queries as q
        with patch.object(q, "list_countries", return_value=["US"]), \
             patch.object(q, "get_max_limits", return_value=(1000, 5)), \
             patch.object(q, "all_country_stats", return_value={"US": {"total": 10, "elite": 5, "done": False}}):
            self.assertFalse(q.all_countries_done())
        with patch.object(q, "list_countries", return_value=["US"]), \
             patch.object(q, "get_max_limits", return_value=(10, 5)), \
             patch.object(q, "all_country_stats", return_value={"US": {"total": 10, "elite": 5, "done": False}}):
            self.assertTrue(q.all_countries_done())

    def test_notifications_summary_sends_to_log_group_without_file_channel(self):
        from bot_app.notifications import TelegramNotifier
        import config

        class FakeBot:
            send_message = AsyncMock(return_value=None)
            send_document = AsyncMock(return_value=None)

        class FakeApp:
            bot = FakeBot()

        class FakeCtx:
            app = FakeApp()
            file_channel_id = ""
            log_group_id = "-100123"
            owner_id = 1
            logger = config.setup_logging()

        ok = asyncio.run(TelegramNotifier(FakeCtx()).on_summary({"date": "2026-12-23", "countries": ["US"], "country_stats": {"US": {"total": 2, "elite": 1}}, "counts": {}}))
        self.assertTrue(ok)
        FakeBot.send_message.assert_awaited_once()
        FakeBot.send_document.assert_not_awaited()

    def test_build_summary_accepts_explicit_day(self):
        from worker_pkg import queries as q

        class FakeDB:
            def list_countries(self):
                return ["US"]

            def get_all_country_stats(self, day):
                return {"US": {"total": 5, "elite": 1}} if day == "2026-12-27" else {}

            def get_summary_counts(self, day):
                return {"ELITE-RESIDENTIAL/HTTP/US": 1} if day == "2026-12-27" else {}

        with patch.object(q, "_today", return_value="2026-12-28"), \
             patch.object(q, "get_db", return_value=FakeDB()), \
             patch.object(q, "get_max_limits", return_value=(1000, 10)):
            s = q.build_summary("2026-12-27")
        self.assertEqual(s["date"], "2026-12-27")
        self.assertEqual(s["counts"], {"ELITE-RESIDENTIAL/HTTP/US": 1})
        self.assertEqual(s["country_stats"], {"US": {"total": 5, "elite": 1}})

    def test_notifications_summary_uploads_even_if_log_group_fails(self):
        from bot_app import notifications as notif
        import config

        class FakeDoc:
            file_id = "file_abc"

        class FakeMsg:
            document = FakeDoc()

        class FakeBot:
            send_message = AsyncMock(side_effect=RuntimeError("log group down"))
            send_document = AsyncMock(return_value=FakeMsg())

        class FakeApp:
            bot = FakeBot()

        class FakeCtx:
            app = FakeApp()
            file_channel_id = "-100999"
            log_group_id = "-100123"
            owner_id = 1
            logger = config.setup_logging()

        def fake_export(_day, _cat, out_path):
            Path(out_path).write_text("http://1.2.3.4:8080\n", encoding="utf-8")
            return 1

        with patch.object(notif, "export_category_txt", side_effect=fake_export), \
             patch.object(notif, "register_channel_archive") as mock_reg:
            ok = asyncio.run(
                notif.TelegramNotifier(FakeCtx()).on_summary({
                    "date": "2026-12-27",
                    "countries": ["US"],
                    "country_stats": {"US": {"total": 1, "elite": 1}},
                    "counts": {"ELITE-RESIDENTIAL/HTTP/US": 1},
                })
            )
        self.assertTrue(ok)
        FakeBot.send_message.assert_awaited_once()
        FakeBot.send_document.assert_awaited_once()
        mock_reg.assert_called_once()

    def test_notifications_summary_false_when_file_channel_fails(self):
        from bot_app import notifications as notif
        import config

        class FakeBot:
            send_message = AsyncMock(return_value=None)
            send_document = AsyncMock(side_effect=RuntimeError("forbidden"))

        class FakeApp:
            bot = FakeBot()

        class FakeCtx:
            app = FakeApp()
            file_channel_id = "-100999"
            log_group_id = "-100123"
            owner_id = 1
            logger = config.setup_logging()

        def fake_export(_day, _cat, out_path):
            Path(out_path).write_text("http://1.2.3.4:8080\n", encoding="utf-8")
            return 1

        with patch.object(notif, "export_category_txt", side_effect=fake_export):
            ok = asyncio.run(
                notif.TelegramNotifier(FakeCtx()).on_summary({
                    "date": "2026-12-27",
                    "countries": ["US"],
                    "country_stats": {"US": {"total": 1, "elite": 1}},
                    "counts": {"ELITE-RESIDENTIAL/HTTP/US": 1},
                })
            )
        self.assertFalse(ok)

    def test_split_file_chunks_and_owner_batch_restore(self):
        from bot_app.notifications import _split_file_chunks
        from worker_pkg import loop as lp

        src = Path("data") / "tmp_chunk_test.txt"
        src.parent.mkdir(parents=True, exist_ok=True)
        src.write_text("\n".join(f"http://1.2.3.{i}:8080" for i in range(1, 11)) + "\n", encoding="utf-8")
        try:
            chunks = _split_file_chunks(src, "2026-12-27_TEST", max_bytes=60)
            self.assertGreater(len(chunks), 1)
            total_lines = sum(n for _, _, n in chunks)
            self.assertEqual(total_lines, 10)
            for p, _, _ in chunks:
                p.unlink(missing_ok=True)
        finally:
            src.unlink(missing_ok=True)

        orig_batch = list(lp.STATE["owner_batch"])
        orig_num = lp.STATE["owner_batch_num"]
        try:
            lp.STATE["owner_batch"] = ["line1", "line2"]
            lp.STATE["owner_batch_num"] = 5
            asyncio.run(lp._flush_owner_batch(AsyncMock(return_value=False), force=True))
            self.assertEqual(lp.STATE["owner_batch"], ["line1", "line2"])
            self.assertEqual(lp.STATE["owner_batch_num"], 5)
        finally:
            lp.STATE["owner_batch"] = orig_batch
            lp.STATE["owner_batch_num"] = orig_num

    def test_archive_cleanup_schema_and_upload_before_delete(self):
        from bot_app import archive_cleanup as ac
        from storage_pkg import VaultDB
        import config

        db = VaultDB(Path("data") / "test_archive.db")
        db.register_archive("old_f1", "ELITE-RESIDENTIAL", "2026-12-20", 2, "old1.txt", message_id=101, chat_id="-100999")
        db.register_archive("old_f2", "TOXIC", "2026-12-21", 1, "old2.txt", message_id=102, chat_id="-100999")
        all_entries = db.get_all_archive_entries()
        self.assertEqual(len(all_entries), 2)
        self.assertEqual({e["message_id"] for e in all_entries}, {101, 102})
        self.assertEqual(db.delete_archive_entries(["old_f1"]), 1)
        self.assertEqual([e["file_id"] for e in db.get_all_archive_entries()], ["old_f2"])
        db.close()

        class FakeTGFile:
            def __init__(self, payload: str):
                self.payload = payload

            async def download_to_drive(self, custom_path: str):
                Path(custom_path).write_text(self.payload, encoding="utf-8")

        class FakeDoc:
            def __init__(self, fid: str):
                self.file_id = fid

        class FakeSentMsg:
            def __init__(self, mid: int, fid: str):
                self.message_id = mid
                self.document = FakeDoc(fid)

        call_order = []

        class FakeBot:
            def __init__(self, fail_upload: bool = False):
                self.fail_upload = fail_upload
                self.deleted = []

            async def get_file(self, file_id: str):
                return FakeTGFile("http://1.2.3.4:8080\nhttp://5.6.7.8:8080\n")

            async def send_document(self, **kwargs):
                call_order.append("upload")
                if self.fail_upload:
                    raise RuntimeError("upload boom")
                return FakeSentMsg(501, "new_f1")

            async def delete_message(self, chat_id, message_id):
                call_order.append("delete")
                self.deleted.append((chat_id, message_id))

        class FakeCtx:
            def __init__(self, bot):
                self.app = type("A", (), {"bot": bot})()
                self.file_channel_id = "-100999"
                self.owner_id = 1
                self.logger = config.setup_logging()
                self.db = type("D", (), {"set_setting": lambda *_: None, "get_setting": lambda *_a: 0.0})()

        async def fake_check_stream(proxies, on_result=None, **_kw):
            if on_result:
                await on_result({"proxy": "http://1.2.3.4:8080", "label": "ELITE-RESIDENTIAL"})
            return len(proxies), 1

        old_entries = [
            {"file_id": "old_f1", "category": "ELITE-RESIDENTIAL", "date": "2026-12-20", "count": 2, "message_id": 101, "chat_id": "-100999"}
        ]

        # 1) Upload failure: MUST NOT delete old messages or rows
        fail_bot = FakeBot(fail_upload=True)
        with patch.object(ac, "get_all_channel_archive_entries", return_value=old_entries), \
             patch.object(ac, "check_stream_async", side_effect=fake_check_stream), \
             patch.object(ac, "register_channel_archive") as mock_reg, \
             patch.object(ac, "delete_channel_archive_entries") as mock_del:
            res_fail = asyncio.run(ac.run_archive_cleanup(FakeCtx(fail_bot), reason="test"))
        self.assertEqual(res_fail["status"], "upload_failed")
        self.assertEqual(fail_bot.deleted, [])
        mock_reg.assert_not_called()
        mock_del.assert_not_called()

        # 2) Success: uploads BEFORE deleting old message and removes old DB row
        call_order.clear()
        ok_bot = FakeBot(fail_upload=False)
        with patch.object(ac, "get_all_channel_archive_entries", return_value=old_entries), \
             patch.object(ac, "check_stream_async", side_effect=fake_check_stream), \
             patch.object(ac, "register_channel_archive") as mock_reg, \
             patch.object(ac, "delete_channel_archive_entries") as mock_del:
            res_ok = asyncio.run(ac.run_archive_cleanup(FakeCtx(ok_bot), reason="test"))
        self.assertEqual(res_ok["status"], "ok")
        self.assertEqual(call_order, ["upload", "delete"])
        self.assertEqual(ok_bot.deleted, [("-100999", 101)])
        mock_reg.assert_called_once()
        mock_del.assert_called_once_with(["old_f1"])

        # 3) Zero alive: aborts safely and keeps old files untouched
        async def fake_check_none(proxies, on_result=None, **_kw):
            return len(proxies), 0

        none_bot = FakeBot(fail_upload=False)
        with patch.object(ac, "get_all_channel_archive_entries", return_value=old_entries), \
             patch.object(ac, "check_stream_async", side_effect=fake_check_none), \
             patch.object(ac, "delete_channel_archive_entries") as mock_del:
            res_none = asyncio.run(ac.run_archive_cleanup(FakeCtx(none_bot), reason="test"))
        self.assertEqual(res_none["status"], "no_alive")
        self.assertEqual(none_bot.deleted, [])
        mock_del.assert_not_called()

    def test_private_auth_cleanup_isolated_and_deletes_notices(self):
        from bot_app import archive_cleanup as ac
        from bot_app.notifications import TelegramNotifier
        from storage_pkg import VaultDB
        import config

        db = VaultDB(Path("data") / "test_auth_cleanup.db")
        db.register_auth_channel_msg("-100999", 201, "", "notice")
        db.register_auth_channel_msg("-100999", 202, "auth_old_doc", "doc")
        self.assertEqual(len(db.get_auth_channel_msgs()), 2)
        # Ensure auth messages never appear in public channel_archive
        self.assertEqual(db.get_all_archive_entries(), [])

        class FakeTGFile:
            async def download_to_drive(self, custom_path: str):
                Path(custom_path).write_text(
                    "socks5://user1:pass1@1.2.3.4:1080\nsocks5://dead:dead@5.6.7.8:1080\n",
                    encoding="utf-8",
                )

        class FakeDoc:
            def __init__(self, fid: str):
                self.file_id = fid

        class FakeSentMsg:
            def __init__(self, mid: int, fid: str):
                self.message_id = mid
                self.document = FakeDoc(fid)

        call_order = []

        class FakeBot:
            def __init__(self):
                self.deleted = []

            async def get_file(self, _fid: str):
                return FakeTGFile()

            async def send_document(self, **kwargs):
                call_order.append(("upload", kwargs.get("filename")))
                return FakeSentMsg(901, "auth_new_combined")

            async def delete_message(self, chat_id, message_id):
                call_order.append(("delete", message_id))
                self.deleted.append((chat_id, message_id))

        class FakeCtx:
            def __init__(self, bot, vdb):
                self.app = type("A", (), {"bot": bot})()
                self.file_channel_id = "-100999"
                self.owner_id = 1
                self.db = vdb
                self.logger = config.setup_logging()

        async def fake_verify(items):
            return [it for it in items if "user1:pass1" in it["proxy"]]

        bot = FakeBot()
        ctx = FakeCtx(bot, db)
        with patch.object(ac, "verify_auth_items_async", side_effect=fake_verify):
            res = asyncio.run(ac._cleanup_private_auth_archive(ctx, TelegramNotifier(ctx)))

        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["alive"], 1)
        self.assertEqual(res["dead_removed"], 1)
        self.assertEqual(res["deleted_msgs"], 2)
        self.assertEqual(call_order[0][0], "upload")
        self.assertIn("combined_auth_private", call_order[0][1])
        self.assertEqual(bot.deleted, [("-100999", 201), ("-100999", 202)])
        # New combined auth doc tracked ONLY in auth_channel_msgs, NEVER in public channel_archive
        remaining = db.get_auth_channel_msgs()
        self.assertEqual(len(remaining), 1)
        self.assertEqual(remaining[0]["file_id"], "auth_new_combined")
        self.assertEqual(db.get_all_archive_entries(), [])
        db.close()

    def test_web_server_fail_closed_and_template(self):
        import web_server
        ok, code, _ = web_server._check_logs_auth(type("R", (), {"headers": {}})(), "", False)
        self.assertFalse(ok)
        self.assertEqual(code, 403)
        ok, code, _ = web_server._check_logs_auth(type("R", (), {"headers": {"X-Logs-Token": "tok"}})(), "tok", False)
        self.assertTrue(ok)
        self.assertEqual(code, 200)

        os.makedirs("templates", exist_ok=True)
        shutil.copy(ROOT / "templates" / "index.html", Path("templates") / "index.html")
        rendered = web_server._render_index_html({"scraper_state": "scanning", "clean_proxies": 12}, 120, True)
        self.assertIn("12", rendered)
        self.assertNotIn("{{", rendered)
        self.assertNotIn("{%", rendered)

    def test_checkerproxy_archive_default_and_sequential_fetch(self):
        import json
        from sources_pkg import DEFAULT_SOURCES, SOURCE_LAST_COUNT
        from sources_pkg.fetcher import _fetch_checkerproxy_archive, _is_checkerproxy_archive_url

        self.assertIn("checkerproxy-archive", DEFAULT_SOURCES)
        self.assertEqual(DEFAULT_SOURCES["checkerproxy-archive"], "https://checkerproxy.net/v1/landing/archive")
        self.assertTrue(_is_checkerproxy_archive_url("https://checkerproxy.net/v1/landing/archive"))
        self.assertTrue(_is_checkerproxy_archive_url("https://checkerproxy.net/v1/landing/archive/2026-12-23"))
        self.assertFalse(_is_checkerproxy_archive_url("https://checkerproxy.net/api/archive"))

        called_urls = []

        async def fake_safe_get(_session, url, _timeout, _headers=None):
            called_urls.append(url)
            if url == "https://checkerproxy.net/v1/landing/archive":
                body = json.dumps({
                    "data": {
                        "items": [
                            {"date": "2026-12-23", "proxyCount": 2},
                            {"date": "2026-12-22", "proxyCount": 0},
                            {"date": "../evil", "proxyCount": 1},
                            {"date": "2026-12-21", "proxyCount": 2},
                            {"date": "2026-12-20", "proxyCount": 1},
                        ]
                    }
                })
                return 200, {}, body, False
            if url.endswith("/2026-12-23"):
                return 200, {}, json.dumps({"data": {"proxyList": ["1.2.3.4:8080", "5.6.7.8:3128"]}}), False
            if url.endswith("/2026-12-21"):
                return 404, {}, "", False
            if url.endswith("/2026-12-20"):
                return 200, {}, json.dumps({"data": {"proxyList": ["5.6.7.8:3128", "9.10.11.12:1080"]}}), False
            return 404, {}, "", False

        with patch("sources_pkg.fetcher._safe_get", new=fake_safe_get), \
             patch("sources_pkg.fetcher.asyncio.sleep", new=AsyncMock(return_value=None)):
            res = asyncio.run(_fetch_checkerproxy_archive(None, "checkerproxy-archive", DEFAULT_SOURCES["checkerproxy-archive"]))

        self.assertTrue(res["ok"])
        self.assertEqual(called_urls, [
            "https://checkerproxy.net/v1/landing/archive",
            "https://checkerproxy.net/v1/landing/archive/2026-12-23",
            "https://checkerproxy.net/v1/landing/archive/2026-12-21",
            "https://checkerproxy.net/v1/landing/archive/2026-12-20",
        ])
        self.assertEqual(res["count"], 3)
        self.assertEqual(SOURCE_LAST_COUNT["checkerproxy-archive"], 3)
        self.assertEqual(res["lines"], ["http://1.2.3.4:8080", "http://5.6.7.8:3128", "http://9.10.11.12:1080"])


if __name__ == "__main__":
    unittest.main()
