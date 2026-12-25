"""合同业务数据：ID/时间/流水号、payload 组装与校验。"""

from __future__ import annotations

import copy
import os
import random
import re
import tempfile
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from niuma.modules.contract.constants import LABELS


def gen_id19() -> int:
    first = str(random.randint(1, 9))
    rest = "".join(str(random.randint(0, 9)) for _ in range(18))
    return int(first + rest)


def gen_uuid() -> str:
    return uuid.uuid4().hex


TIME_FIELDS = (
    "pushTime",
    "createTime",
    "updateTime",
    "approvalStartTime",
    "approvalCompletionTime",
    "finalizeCompletionTime",
    "sealCompletionTime",
)


def now_iso() -> str:
    """请求发起时刻（ISO-8601，纳秒补零），用于 payload 的时间字段。"""
    return datetime.now().strftime("%Y-%m-%dT%H:%M:%S.%f") + "000"


def refresh_time_fields(obj, stamp: str) -> None:
    """递归把 payload 中的时间字段刷新为 stamp（原地修改）。"""
    if isinstance(obj, dict):
        for key, value in obj.items():
            if key in TIME_FIELDS:
                obj[key] = stamp
            else:
                refresh_time_fields(value, stamp)
    elif isinstance(obj, list):
        for item in obj:
            refresh_time_fields(item, stamp)


NAME_SUFFIX_RE = re.compile(r"_(?:\d{8,12}|外网|内网)$")


def strip_name_suffix(name: str) -> str:
    value = str(name or "").strip()
    while True:
        stripped = NAME_SUFFIX_RE.sub("", value).strip()
        if stripped == value:
            return value
        value = stripped


def deep_copy(obj):
    return copy.deepcopy(obj)


class DailySerial:
    """当日 4 位流水号，持久化到工作台数据目录。"""

    def __init__(self, state_path: Path, persist: bool = True) -> None:
        self.persist = persist
        self.state_path = Path(state_path)
        self.today = datetime.now().strftime("%Y%m%d")
        self.seq = self._load()

    def _load(self) -> int:
        try:
            import json

            state = json.loads(self.state_path.read_text(encoding="utf-8"))
            if str(state.get("date", "")) == self.today:
                return int(state.get("seq") or 0)
        except Exception:
            pass
        return 0

    def next(self) -> str:
        self.seq = self.seq % 9999 + 1
        if self.persist:
            import json

            try:
                self.state_path.parent.mkdir(parents=True, exist_ok=True)
                fd, tmp_name = tempfile.mkstemp(
                    dir=str(self.state_path.parent),
                    prefix=self.state_path.name,
                    suffix=".tmp",
                )
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    json.dump(
                        {"date": self.today, "seq": self.seq},
                        handle,
                        ensure_ascii=False,
                    )
                os.replace(tmp_name, self.state_path)
            except Exception:
                pass
        return f"{self.seq:04d}"


def _set_contract_id(data, cid, new_ids):
    main = data["contractMain"]
    main["id"] = cid
    main["oldContractId"] = cid
    main["frameContractId"] = cid

    for key in ("contractSignList", "contractGuaranteeList", "contractTargetList",
                "contractProgressList", "applicableCompanyList", "contractPerformerList"):
        for row in data.get(key, []):
            row["contractId"] = cid
            if new_ids or not row.get("id"):
                row["id"] = gen_id19()

    ext = data["contractMainExt"]
    ext["contractId"] = cid
    if new_ids or not ext.get("id"):
        ext["id"] = gen_id19()

    seal = data["sealDetailVO"]
    seal["contractId"] = cid
    if new_ids or not seal.get("id"):
        seal["id"] = gen_id19()
    for row in seal.get("sealItems", []):
        if new_ids or not row.get("id"):
            row["id"] = gen_id19()
    for row in seal.get("sealSignList", []):
        if new_ids or not row.get("id"):
            row["id"] = gen_id19()


def prepare_contract_payload(form_data, settings, classification, cid, new_ids, serial=None):
    data = deep_copy(form_data)
    data = {k: v for k, v in data.items() if k not in ("frameContMain", "signs", "companys", "targets")}
    main = data["contractMain"]
    main["classification"] = classification
    main["signType"] = settings["mode"]

    # 新增时按“输入名称_YYYYMMDD0001”自动命名；更新时保持原名不动
    if (settings["push_type"] == "add" and settings.get("auto_name", True)
            and serial is not None):
        base_name = strip_name_suffix(main.get("contractName", "")) or "合同"
        main["contractName"] = f"{base_name}_{serial.today}{serial.next()}"

    if settings["push_type"] == "add" and settings.get("auto_code", True):
        stamp = datetime.now().strftime("%Y%m%d%H%M%S")
        main["contractCode"] = f"WJY{stamp}TEST{random.randint(1000, 9999)}"
        main["initCode"] = f"WJY{stamp}TEST{random.randint(1000, 9999)}"

    _set_contract_id(data, cid, new_ids)
    stamp = now_iso()
    refresh_time_fields(data, stamp)
    return {
        "traceId": gen_uuid(),
        "pushTime": stamp,
        "pushType": settings["push_type"],
        "pushData": data,
    }


def prepare_frame_payload(form_data, settings, contract_id, new_ids):
    frame_main = deep_copy(form_data["frameContMain"])
    frame_main["contractId"] = contract_id
    if new_ids or not frame_main.get("id"):
        frame_main["id"] = gen_id19()

    signs = deep_copy(form_data.get("signs", []))
    companys = deep_copy(form_data.get("companys", []))
    targets = deep_copy(form_data.get("targets", []))

    for rows in (signs, companys, targets):
        for row in rows:
            row["contractId"] = contract_id
            row["frameContId"] = frame_main["id"]
            if new_ids or not row.get("id"):
                row["id"] = gen_id19()

    data = {
        "frameContMain": frame_main,
        "signs": signs,
        "companys": companys,
        "targets": targets,
        "fileList": [],
    }
    stamp = now_iso()
    refresh_time_fields(data, stamp)
    return {
        "traceId": gen_uuid(),
        "pushTime": stamp,
        "pushType": settings["push_type"],
        "pushData": data,
    }


def validate_data(form_data, settings):
    errs = []
    if not settings["base_url"]:
        errs.append("接口地址")
    if not settings["public_key"]:
        errs.append("公钥")
    if not settings["private_key"]:
        errs.append("私钥")

    def need(prefix, row, keys):
        for key in keys:
            value = row.get(key)
            if value is None or str(value).strip() == "":
                errs.append(f"{prefix}{LABELS.get(key, key)}")

    main = form_data["contractMain"]
    main_required = ["contractName", "createCode", "deptMasterDataId"]
    if not (settings["push_type"] == "add" and settings.get("auto_code", True)):
        main_required.append("contractCode")
    need("合同主表-", main, main_required)
    ext = form_data["contractMainExt"]
    need("合同扩展-", ext, ["contractingMasterDataId", "contractingParty",
                            "contractingPartyCode", "contractingPartyId"])
    if not form_data["contractSignList"]:
        errs.append("签署方：至少一条")
    if not form_data["applicableCompanyList"]:
        errs.append("适用公司：至少一条")
    else:
        for idx, row in enumerate(form_data["applicableCompanyList"], 1):
            need(f"适用公司第{idx}行-", row,
                 ["applicableCompany", "applicableCompanyCode", "applicableCompanyId", "id"])
    if not form_data["contractPerformerList"]:
        errs.append("承办/履约人员：至少一条")
    else:
        for idx, row in enumerate(form_data["contractPerformerList"], 1):
            need(f"承办/履约人员第{idx}行-", row,
                 ["undertakeCode", "undertaker", "undertakerId", "undertakeDept",
                  "undertakeDeptId", "undertakeDeptMasterDataId", "id"])

    if settings["mode"] == "frame":
        fm = form_data["frameContMain"]
        need("框架协议主体-", fm, ["contractingMasterDataId", "deptMasterDataId"])
        if not form_data.get("signs"):
            errs.append("框架签约主体：至少一条")
        if not form_data.get("targets"):
            errs.append("框架标的物：至少一条")
    return errs
