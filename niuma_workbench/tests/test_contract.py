"""合同模块纯逻辑测试：校验、payload、流水号、成功判定与配置。"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from niuma.modules.contract.config import (
    ContractConfigStore,
    load_default_config,
)
from niuma.modules.contract.services.api import is_success, result_detail
from niuma.modules.contract.services.data import (
    DailySerial,
    prepare_contract_payload,
    prepare_frame_payload,
    strip_name_suffix,
    validate_data,
)


def _form_data(config):
    return {
        key: config[key]
        for key in (
            "contractMain",
            "contractMainExt",
            "contractSignList",
            "contractGuaranteeList",
            "contractTargetList",
            "contractProgressList",
            "applicableCompanyList",
            "contractPerformerList",
            "sealDetailVO",
            "fileList",
            "frameContMain",
            "signs",
            "companys",
            "targets",
        )
    }


def _settings(**overrides):
    settings = {
        "base_url": "http://example",
        "public_key": "pub",
        "private_key": "priv",
        "timeout": 10.0,
        "mode": "contract",
        "net": "01",
        "push_type": "add",
        "auto_name": True,
        "auto_code": True,
    }
    settings.update(overrides)
    return settings


class TestContractData(unittest.TestCase):
    def setUp(self) -> None:
        self.config = load_default_config()
        self.form = _form_data(self.config)

    def test_default_data_passes_validation(self) -> None:
        self.assertEqual(validate_data(self.form, _settings()), [])

    def test_missing_required_fields(self) -> None:
        form = json.loads(json.dumps(self.form))
        form["contractMain"]["contractName"] = ""
        form["contractSignList"] = []
        errors = validate_data(form, _settings())
        self.assertIn("合同主表-合同名称", errors)
        self.assertIn("签署方：至少一条", errors)

    def test_contract_payload_add(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            serial = DailySerial(Path(tmp) / "state.json", persist=False)
            payload = prepare_contract_payload(
                self.form, _settings(), "01", 1234567890123456789, True,
                serial=serial,
            )
            push = payload["pushData"]
            main = push["contractMain"]
            self.assertEqual(payload["pushType"], "add")
            self.assertEqual(main["signType"], "contract")
            self.assertEqual(main["classification"], "01")
            self.assertEqual(main["id"], 1234567890123456789)
            self.assertIn(f"_{serial.today}0001", main["contractName"])
            self.assertTrue(main["contractCode"].startswith("WJY"))
            self.assertIn("TEST", main["contractCode"])
            self.assertNotIn("frameContMain", push)
            self.assertNotIn("signs", push)
            self.assertEqual(payload["pushTime"], main["createTime"])

    def test_contract_payload_update_keeps_name_and_id(self) -> None:
        payload = prepare_contract_payload(
            self.form, _settings(push_type="update"), "02", 1234567890123456789, False
        )
        main = payload["pushData"]["contractMain"]
        self.assertEqual(main["id"], 1234567890123456789)
        self.assertEqual(main["classification"], "02")
        self.assertEqual(payload["pushType"], "update")

    def test_frame_payload(self) -> None:
        payload = prepare_frame_payload(
            self.form, _settings(mode="frame"), 1234567890123456789, True
        )
        push = payload["pushData"]
        self.assertEqual(
            set(push), {"frameContMain", "signs", "companys", "targets", "fileList"}
        )
        self.assertEqual(push["frameContMain"]["contractId"], 1234567890123456789)
        self.assertEqual(push["fileList"], [])
        for row in push["signs"] + push["companys"] + push["targets"]:
            self.assertEqual(row["contractId"], 1234567890123456789)
            self.assertEqual(row["frameContId"], push["frameContMain"]["id"])

    def test_supplement_fields(self) -> None:
        main = self.form["contractMain"]
        self.assertEqual(main["isSupplement"], "0")
        self.assertIn("supplementReasonType", main)
        payload = prepare_contract_payload(
            self.form, _settings(), "01", 1234567890123456789, True
        )
        push_main = payload["pushData"]["contractMain"]
        self.assertEqual(push_main["isSupplement"], "0")
        self.assertEqual(push_main["supplementReasonType"], "")

    def test_pay_upper_no_field(self) -> None:
        self.assertEqual(self.form["contractMain"]["payUpperNo"], 1000000.0)
        payload = prepare_contract_payload(
            self.form, _settings(), "01", 1234567890123456789, True
        )
        self.assertEqual(
            payload["pushData"]["contractMain"]["payUpperNo"], 1000000.0
        )

    def test_strip_name_suffix(self) -> None:
        self.assertEqual(strip_name_suffix("合同_202612140001"), "合同")
        self.assertEqual(strip_name_suffix("合同_内网"), "合同")
        self.assertEqual(strip_name_suffix("合同"), "合同")

    def test_daily_serial_persists(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.json"
            serial = DailySerial(path)
            self.assertEqual(serial.next(), "0001")
            self.assertEqual(serial.next(), "0002")
            again = DailySerial(path)
            self.assertEqual(again.next(), "0003")

    def test_is_success(self) -> None:
        self.assertTrue(is_success({"code": 0, "data": {"code": 0}}))
        self.assertTrue(is_success({"code": 200}))
        self.assertTrue(is_success({"success": True}))
        self.assertTrue(is_success({"code": 0, "data": "ok"}))
        self.assertFalse(is_success({"code": 1}))
        self.assertFalse(is_success({"code": 0, "data": {"code": 1}}))
        self.assertFalse(is_success("raw"))
        self.assertIn("内层code=1", result_detail({"code": 0, "data": {"code": 1, "msg": "失败"}}))


class TestContractConfigStore(unittest.TestCase):
    def test_default_config_resource(self) -> None:
        config = load_default_config()
        self.assertIn("contractMain", config)
        self.assertEqual(config["settings"]["base_url"], "")
        self.assertEqual(config["settings"]["public_key"], "")

    def test_save_and_load(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            store = ContractConfigStore(base_dir=base, legacy_locations=[])
            config = load_default_config()
            config["settings"]["base_url"] = "http://example"
            store.save(config)
            loaded, source, kind = ContractConfigStore(
                base_dir=base, legacy_locations=[]
            ).load_startup()
            self.assertEqual(kind, "new")
            self.assertEqual(loaded["settings"]["base_url"], "http://example")
            self.assertEqual(source, store.path)

    def test_load_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cfg.json"
            path.write_text(
                json.dumps({"settings": {"base_url": "u"}, "contractMain": {}}),
                encoding="utf-8",
            )
            store = ContractConfigStore(base_dir=Path(tmp), legacy_locations=[])
            loaded = store.load_file(path)
            self.assertIsNotNone(loaded)
            assert loaded is not None
            self.assertEqual(loaded["settings"]["base_url"], "u")
            self.assertEqual(loaded["settings"]["timeout"], "10")


if __name__ == "__main__":
    unittest.main()
