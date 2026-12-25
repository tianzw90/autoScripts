"""公共配置模块测试：共享配置读写、旧配置迁移与各模块读取。"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from niuma.modules.confluence.config import ConfluenceConfigStore
from niuma.modules.forge.store import ForgeStore
from niuma.modules.issue.config import IssueConfigStore
from niuma.services.shared_config import SharedConfigStore


class TestSharedConfigStore(unittest.TestCase):
    def test_defaults_without_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = SharedConfigStore(base_dir=Path(tmp))
            self.assertFalse(store.exists())
            self.assertEqual(store.section("confluence")["auth_type"], "pat")
            self.assertEqual(store.section("confluence")["timeout"], 30)
            self.assertEqual(store.section("gitlab")["project"], "")
            self.assertEqual(store.section("ai")["api_key"], "")

    def test_migrates_legacy_confluence_and_issue_configs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "confluence.json").write_text(
                json.dumps(
                    {
                        "confluence_url": "https://conf.example",
                        "token": "conf-token",
                        "auth_type": "basic",
                        "username": "u",
                        "password": "p",
                        "gitlab_url": "https://gitlab.example",
                        "gitlab_token": "gl-token",
                        "gitlab_project": "group/i",
                        "gitlab_verify_ssl": False,
                    }
                ),
                encoding="utf-8",
            )
            (base / "issue_tracker.json").write_text(
                json.dumps(
                    {
                        "gitlab_url": "https://gitlab.example",
                        "token": "gl-token-issue",
                        "project": "group/other",
                    }
                ),
                encoding="utf-8",
            )
            # 让 confluence.json 的修改时间更新，模拟用户在知识库模块里改过 GitLab 配置
            conf_time = (base / "issue_tracker.json").stat().st_mtime + 10
            os.utime(base / "confluence.json", (conf_time, conf_time))
            store = SharedConfigStore(base_dir=base)
            self.assertTrue(store.exists())
            self.assertEqual(store.section("confluence")["url"], "https://conf.example")
            self.assertEqual(store.section("confluence")["token"], "conf-token")
            self.assertEqual(store.section("confluence")["auth_type"], "basic")
            self.assertEqual(store.section("confluence")["username"], "u")
            self.assertEqual(store.section("gitlab")["url"], "https://gitlab.example")
            self.assertEqual(store.section("gitlab")["project"], "group/i")
            self.assertEqual(store.section("gitlab")["token"], "gl-token")
            self.assertFalse(store.section("gitlab")["verify_ssl"])
            reloaded = SharedConfigStore(base_dir=base)
            self.assertEqual(reloaded.section("gitlab")["project"], "group/i")

    def test_save_and_reload(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            store = SharedConfigStore(base_dir=base)
            store.section("confluence").update({"url": "https://c", "token": "t1"})
            store.section("gitlab").update(
                {"url": "https://g", "token": "t2", "project": "p/q"}
            )
            store.section("ai")["api_key"] = "sk-123"
            store.save()
            loaded = json.loads((base / "shared_config.json").read_text(encoding="utf-8"))
            self.assertEqual(loaded["confluence"]["token"], "t1")
            self.assertEqual(loaded["gitlab"]["project"], "p/q")
            self.assertEqual(loaded["ai"]["api_key"], "sk-123")
            again = SharedConfigStore(base_dir=base)
            self.assertEqual(again.section("ai")["api_key"], "sk-123")


class TestModulesReadSharedConfig(unittest.TestCase):
    def test_confluence_store_reads_and_writes_shared_config(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            store = ConfluenceConfigStore(base_dir=base)
            store.data.update(
                {
                    "confluence_url": "https://conf.example",
                    "token": "conf-token",
                    "gitlab_url": "https://gitlab.example",
                    "gitlab_token": "gl-token",
                    "gitlab_project": "group/i",
                    "space_key": "SCF",
                }
            )
            store.save()

            shared = json.loads((base / "shared_config.json").read_text(encoding="utf-8"))
            self.assertEqual(shared["confluence"]["url"], "https://conf.example")
            self.assertEqual(shared["confluence"]["token"], "conf-token")
            self.assertEqual(shared["gitlab"]["token"], "gl-token")
            self.assertEqual(shared["gitlab"]["project"], "group/i")
            # confluence.json 只保留模块自身设置，不再存连接信息
            module_file = json.loads((base / "confluence.json").read_text(encoding="utf-8"))
            self.assertEqual(module_file["space_key"], "SCF")
            self.assertNotIn("token", module_file)
            self.assertNotIn("gitlab_token", module_file)

            reloaded = ConfluenceConfigStore(base_dir=base)
            self.assertEqual(reloaded.data["confluence_url"], "https://conf.example")
            self.assertEqual(reloaded.data["gitlab_project"], "group/i")

            # 公共配置被修改后 reload_shared 能读到新值
            shared["confluence"]["url"] = "https://conf2.example"
            (base / "shared_config.json").write_text(
                json.dumps(shared, ensure_ascii=False), encoding="utf-8"
            )
            reloaded.reload_shared()
            self.assertEqual(reloaded.data["confluence_url"], "https://conf2.example")

    def test_issue_store_reads_and_writes_shared_config(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            store = IssueConfigStore(base_dir=base)
            store.data.update(
                {
                    "gitlab_url": "https://gitlab.example",
                    "token": "gl-token",
                    "project": "group/i",
                }
            )
            store.save()
            shared = json.loads((base / "shared_config.json").read_text(encoding="utf-8"))
            self.assertEqual(shared["gitlab"]["token"], "gl-token")
            self.assertEqual(shared["gitlab"]["project"], "group/i")

            reloaded = IssueConfigStore(base_dir=base)
            self.assertEqual(reloaded.data["token"], "gl-token")
            self.assertTrue(reloaded.exists())

            shared["gitlab"]["token"] = "gl-token-2"
            (base / "shared_config.json").write_text(
                json.dumps(shared, ensure_ascii=False), encoding="utf-8"
            )
            reloaded.reload_shared()
            self.assertEqual(reloaded.data["token"], "gl-token-2")

    def test_forge_store_uses_shared_ai_api_key(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            store = ForgeStore(base / "forge.db")
            try:
                store.save_settings(
                    {
                        "llm": {
                            "profiles": [
                                {
                                    "id": "p1",
                                    "name": "Mock",
                                    "baseUrl": "http://x/v1",
                                    "apiKey": "sk-from-settings",
                                    "modelName": "m1",
                                }
                            ],
                            "fastProfileId": "p1",
                            "strongProfileId": "p1",
                        }
                    }
                )
                shared_path = base / "shared_config.json"
                shared = json.loads(shared_path.read_text(encoding="utf-8"))
                self.assertEqual(shared["ai"]["api_key"], "sk-from-settings")
                self.assertEqual(store.resolve_profile("strong")["apiKey"], "sk-from-settings")
                self.assertEqual(
                    store.get_settings()["llm"]["profiles"][0]["apiKey"], "sk-from-settings"
                )

                # 外部（公共配置页）修改 API Key 后立即生效
                shared["ai"]["api_key"] = "sk-new"
                shared_path.write_text(json.dumps(shared, ensure_ascii=False), encoding="utf-8")
                store.shared_config.reload()
                self.assertEqual(store.resolve_profile("strong")["apiKey"], "sk-new")
                self.assertEqual(
                    store.get_settings()["llm"]["profiles"][0]["apiKey"], "sk-new"
                )
            finally:
                store.close()

    def test_forge_migrates_legacy_api_key_from_db(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            legacy = ForgeStore(base / "forge.db")
            # 直接写旧版设置（含 apiKey），模拟升级前的 forge.db
            legacy._set_setting_row(
                "llm",
                {
                    "profiles": [
                        {
                            "id": "p1",
                            "name": "旧模型",
                            "baseUrl": "http://x/v1",
                            "apiKey": "sk-legacy",
                            "modelName": "m1",
                        }
                    ],
                    "fastProfileId": "p1",
                    "strongProfileId": "p1",
                },
            )
            legacy.close()
            self.assertFalse((base / "shared_config.json").exists())
            store = ForgeStore(base / "forge.db")
            try:
                shared = json.loads(
                    (base / "shared_config.json").read_text(encoding="utf-8")
                )
                self.assertEqual(shared["ai"]["api_key"], "sk-legacy")
                self.assertEqual(store.resolve_profile("strong")["apiKey"], "sk-legacy")
            finally:
                store.close()


class TestAppConfigModuleUi(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        from PySide6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])

    def test_save_and_reload(self) -> None:
        from niuma.modules.appconfig.module import AppConfigModule

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            store = SharedConfigStore(base_dir=base)
            logs = []
            module = AppConfigModule(
                lambda level, message: logs.append((level, message)), store=store
            )
            try:
                module.ed_confluence_url.setText("http://conf.example")
                module.ed_confluence_token.setText("conf-token")
                module.ed_gitlab_url.setText("http://gitlab.example")
                module.ed_gitlab_token.setText("gl-token")
                module.ed_gitlab_project.setText("supply-chain-fulfillment/i")
                module.ed_ai_api_key.setText("sk-abc")
                self.assertTrue(module._save())
                shared = json.loads(
                    (base / "shared_config.json").read_text(encoding="utf-8")
                )
                self.assertEqual(shared["confluence"]["url"], "http://conf.example")
                self.assertEqual(shared["confluence"]["token"], "conf-token")
                self.assertEqual(shared["gitlab"]["token"], "gl-token")
                self.assertEqual(
                    shared["gitlab"]["project"], "supply-chain-fulfillment/i"
                )
                self.assertEqual(shared["ai"]["api_key"], "sk-abc")
                self.assertTrue(any("公共配置已保存" in msg for _l, msg in logs))

                # 重建模块，能读回刚保存的值
                again = AppConfigModule(lambda _l, _m: None, store=SharedConfigStore(base_dir=base))
                try:
                    self.assertEqual(again.ed_confluence_token.text(), "conf-token")
                    self.assertEqual(again.ed_gitlab_project.text(), "supply-chain-fulfillment/i")
                    self.assertEqual(again.ed_ai_api_key.text(), "sk-abc")
                finally:
                    again.deleteLater()
            finally:
                module.deleteLater()

    def test_invalid_url_is_rejected(self) -> None:
        from niuma.modules.appconfig.module import AppConfigModule

        with tempfile.TemporaryDirectory() as tmp:
            store = SharedConfigStore(base_dir=Path(tmp))
            module = AppConfigModule(lambda _l, _m: None, store=store)
            try:
                module.ed_gitlab_url.setText("gitlab.example.com")
                with mock.patch(
                    "niuma.modules.appconfig.module.QMessageBox.warning"
                ) as warn:
                    self.assertFalse(module._save())
                    self.assertTrue(warn.called)
                self.assertFalse((Path(tmp) / "shared_config.json").exists())
            finally:
                module.deleteLater()


if __name__ == "__main__":
    unittest.main()
