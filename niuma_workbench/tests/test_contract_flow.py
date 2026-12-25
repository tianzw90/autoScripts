"""合同模块 UI/下发链路测试（假接口，不访问网络）。"""

from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEventLoop, QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from niuma.modules.contract.config import ContractConfigStore  # noqa: E402
from niuma.modules.contract.module import ContractModule  # noqa: E402


def wait_until(predicate, timeout_ms: int = 4000) -> bool:
    deadline = time.monotonic() + timeout_ms / 1000
    loop = QEventLoop()

    def tick() -> None:
        if predicate() or time.monotonic() >= deadline:
            loop.quit()
        else:
            QTimer.singleShot(20, tick)

    tick()
    loop.exec()
    return predicate()


class TestContractFlow(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        store = ContractConfigStore(
            base_dir=self.base, legacy_locations=[]
        )
        self.module = ContractModule(
            lambda _level, _message: None, config_store=store
        )
        self.module.ed_base_url.setText("http://example")
        self.module.ed_public_key.setText("pub")
        self.module.ed_private_key.setText("priv")
        self.module.cmb_net.setCurrentText("外网(01)")

    def tearDown(self) -> None:
        self.module.deleteLater()
        self.app.processEvents()
        self.tmp.cleanup()

    def test_legacy_config_import_on_first_show(self) -> None:
        from niuma.modules.contract.config import load_default_config

        legacy_dir = self.base / "legacy"
        legacy_dir.mkdir()
        config = load_default_config()
        config["settings"].update(
            {
                "base_url": "http://legacy",
                "public_key": "pub",
                "private_key": "priv",
            }
        )
        (legacy_dir / "contract_client_config.json").write_text(
            json.dumps(config, ensure_ascii=False),
            encoding="utf-8",
        )
        new_base = self.base / "new"
        store = ContractConfigStore(
            base_dir=new_base, legacy_locations=[legacy_dir]
        )
        module = ContractModule(
            lambda _level, _message: None, config_store=store
        )
        self.assertEqual(module.ed_base_url.text(), "http://legacy")
        module._initialize_once()
        self.assertTrue((new_base / "contract.json").exists())
        module.deleteLater()

    def test_mode_and_net_linkage(self) -> None:
        module = self.module
        module.cmb_mode.setCurrentText("框架(frame)")
        self.assertTrue(module._nav_buttons["frame_main"].isEnabled())
        module._show_page("frame_main")
        self.assertEqual(module._current_page, "frame_main")
        module.cmb_mode.setCurrentText("合同(contract)")
        self.assertFalse(module._nav_buttons["frame_main"].isEnabled())
        self.assertEqual(module._current_page, "contract_main")
        module.cmb_net.setCurrentText("内网(02)")
        main = module.form_main.get_data()
        self.assertEqual(main["classification"], "02")

    def test_supplement_fields_with_old_config(self) -> None:
        module = self.module
        self.assertIn("isSupplement", module.form_main.vars)
        self.assertIn("supplementReasonType", module.form_main.vars)
        config = module._collect_config()
        config["contractMain"].pop("isSupplement", None)
        config["contractMain"].pop("supplementReasonType", None)
        module._apply_config(config)
        self.assertEqual(
            module.form_main.get_data()["isSupplement"], "0"
        )
        module.form_main.set_value("isSupplement", "1")
        module.form_main.set_value("supplementReasonType", "2")
        main = module.form_main.get_data()
        self.assertEqual(main["isSupplement"], "1")
        self.assertEqual(main["supplementReasonType"], "2")

    def test_id_sync_and_config_roundtrip(self) -> None:
        module = self.module
        module.ed_contract_id.setText("12345")
        module._sync_id_fields()
        main = module.form_main.get_data()
        self.assertEqual(main["id"], 12345)
        self.assertEqual(main["oldContractId"], 12345)
        self.assertEqual(main["frameContractId"], 12345)

        config = module._collect_config()
        module.ed_base_url.setText("changed")
        module._apply_config(config)
        self.assertEqual(module.ed_base_url.text(), "http://example")
        self.assertEqual(module.cmb_net.currentText(), "外网(01)")

    def test_push_worker_contract_and_frame(self) -> None:
        module = self.module
        module.ed_contract_id.setText("1234567890123456789")
        module._sync_id_fields()
        settings = module._settings()
        form_data = module._get_form_data()
        module._token = None
        module._token_key = None

        calls = []

        def fake_post(url, token, payload, timeout):
            calls.append((url, token, payload))
            return 200, '{"code":0}', {"code": 0, "data": {"code": 0}}

        logs = []
        with patch(
            "niuma.modules.contract.module.fetch_token",
            return_value="fake-token",
        ), patch(
            "niuma.modules.contract.module.post_json",
            side_effect=fake_post,
        ), patch(
            "niuma.modules.contract.module.time.sleep",
            return_value=None,
        ):
            results = module._push_worker(
                settings,
                form_data,
                1234567890123456789,
                lambda message, level: logs.append((level, message)),
            )
            self.assertEqual(len(results), 1)
            self.assertEqual(results[0][0], "合同(01)")
            self.assertTrue(results[0][2])
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0][1], "fake-token")

            module.cmb_mode.setCurrentText("框架(frame)")
            frame_settings = module._settings()
            results_frame = module._push_worker(
                frame_settings,
                form_data,
                1234567890123456789,
                lambda message, level: logs.append((level, message)),
            )
            self.assertEqual(
                [item[0] for item in results_frame], ["合同(01)", "框架(01)"]
            )
            self.assertTrue(all(item[2] for item in results_frame))
            self.assertEqual(len(calls), 3)
            self.assertIn(
                "/api/contract/interfacesNew/addOrUpdateFrame", calls[2][0]
            )
        self.assertTrue(any("Token 获取成功" in message for _l, message in logs))
        self.assertTrue(any("合同下发响应" in message for _l, message in logs))

    def test_push_ui_flow(self) -> None:
        module = self.module
        module.ed_contract_id.setText("1234567890123456789")
        module._sync_id_fields()
        module.cmb_mode.setCurrentText("合同(contract)")
        module.cmb_net.setCurrentText("外网(01)")
        messages = []

        def fake_post(url, token, payload, timeout):
            return 200, '{"code":0}', {"code": 0, "data": {"code": 0}}

        def fake_info(parent, title, text):
            messages.append((title, text))

        with patch(
            "niuma.modules.contract.module.fetch_token",
            return_value="fake-token",
        ), patch(
            "niuma.modules.contract.module.post_json",
            side_effect=fake_post,
        ), patch(
            "niuma.modules.contract.module.time.sleep",
            return_value=None,
        ), patch(
            "niuma.modules.contract.module.QMessageBox.information",
            side_effect=fake_info,
        ):
            module._push()
            self.assertTrue(module._running)
            self.assertTrue(wait_until(lambda: not module._running))
        self.assertTrue(module.btn_push.isEnabled())
        self.assertTrue(module.btn_preview.isEnabled())
        self.assertTrue(module.btn_token.isEnabled())
        self.assertTrue(any(title == "下发完成" for title, _text in messages))
        self.assertEqual(module.token_badge.text(), "Token：已获取")


if __name__ == "__main__":
    unittest.main()
