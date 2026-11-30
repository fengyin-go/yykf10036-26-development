"""insurance_change领域服务：承保更换（续保换签）记录。

换签确认时把原保单同步为已到期并签发新保单，借展模块依据这里的
记录判断交接能否继续签收；已签出的回执仍按当时保单号和日期留存对照。
"""
from __future__ import annotations

import datetime
from typing import Any

from app.services.base import BaseModuleService
from app.store import store


class InsuranceChangeService(BaseModuleService):
    MODULE = "insurance_change"
    ENTITY = "承保更换记录"
    OPERATION_TERM = "确认承保"
    LIST_FIELDS = ["更换单号", "承保文物", "原保险单号", "原承保公司", "新保险单号",
                   "新承保公司", "生效日期", "更换状态", "备注说明"]
    REQUIRED_FIELDS = ["更换单号", "承保文物", "原保险单号", "新保险单号", "新承保公司"]
    STATUS_ORDER = ["草稿", "待核保", "已生效", "已作废"]
    ACTION_RULES = {"提交换签": "待核保", "确认承保": "已生效", "作废更换": "已作废"}
    NEGATIVE_ACTIONS = ["作废更换"]

    def _policies(self) -> list[dict[str, Any]]:
        return store.rows("insurance")

    def find_policy(self, policy_no: str) -> dict[str, Any] | None:
        for row in self._policies():
            if row.get("保险单号") == policy_no:
                return row
        return None

    def pending_changes(self, relic_name: str | None = None) -> list[dict[str, Any]]:
        rows = [row for row in store.rows(self.MODULE) if row.get("status") == "待核保"]
        if relic_name is not None:
            rows = [row for row in rows if row.get("承保文物") == relic_name]
        return rows

    def _pending_change_for_policy(
        self, policy_no: str, exclude_id: int | None = None
    ) -> dict[str, Any] | None:
        for row in store.rows(self.MODULE):
            if (
                row.get("原保险单号") == policy_no
                and row.get("status") == "待核保"
                and int(row.get("id", 0)) != (exclude_id or 0)
            ):
                return row
        return None

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        missing = [
            field for field in self.REQUIRED_FIELDS
            if not str(values.get(field) or "").strip()
        ]
        if missing:
            return None, missing
        change_no = str(values.get("更换单号")).strip()
        if any(row.get("更换单号") == change_no for row in store.rows(self.MODULE)):
            return None, [f"更换单号「{change_no}」已存在"]
        policy_no = str(values.get("原保险单号")).strip()
        policy = self.find_policy(policy_no)
        if policy is None:
            return None, [f"原保险单号「{policy_no}」不存在，请先在保险登记完成投保"]
        relic = str(values.get("承保文物")).strip()
        if policy.get("承保文物") != relic:
            return None, [f"原保单{policy_no}的承保文物为「{policy.get('承保文物')}」，与更换标的不符"]
        new_no = str(values.get("新保险单号")).strip()
        if self.find_policy(new_no) is not None:
            return None, [f"新保险单号「{new_no}」已被使用"]
        values = dict(values)
        values["原承保公司"] = policy.get("承保公司", "")
        return super().create_entry(values)

    def run_action(self, entry_id: int, action: str) -> tuple:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        if action == "提交换签":
            return self._submit(entry)
        if action == "确认承保":
            return self._confirm(entry)
        if action == "作废更换":
            return self._void(entry)
        return None, f"动作「{action}」不属于{self.MODULE}可执行范围"

    def _submit(self, entry: dict[str, Any]) -> tuple:
        if entry.get("status") != "草稿":
            return None, f"更换记录{entry.get('更换单号')}当前为{entry.get('status')}，仅草稿可提交换签"
        policy_no = str(entry.get("原保险单号") or "")
        policy = self.find_policy(policy_no)
        if policy is None:
            return None, f"原保险单号「{policy_no}」不存在"
        if policy.get("status") != "已投保":
            return None, f"原保单{policy_no}当前为{policy.get('status')}，仅已投保保单可换签"
        other = self._pending_change_for_policy(policy_no, exclude_id=int(entry.get("id", 0)))
        if other is not None:
            return None, f"原保单{policy_no}已存在待核保的更换记录{other.get('更换单号')}，同一标的同时只能核保一笔换签"
        new_no = str(entry.get("新保险单号") or "")
        if self.find_policy(new_no) is not None:
            return None, f"新保险单号「{new_no}」已被使用"
        entry["status"] = "待核保"
        entry["pending"] = True
        entry["abnormal"] = False
        return entry, f"{self.ENTITY}{entry.get('更换单号')}已提交换签，待核保"

    def _confirm(self, entry: dict[str, Any]) -> tuple:
        if entry.get("status") != "待核保":
            return None, f"更换记录{entry.get('更换单号')}当前为{entry.get('status')}，仅待核保可确认承保"
        policy_no = str(entry.get("原保险单号") or "")
        policy = self.find_policy(policy_no)
        if policy is None:
            return None, f"原保险单号「{policy_no}」不存在"
        if policy.get("status") != "已投保":
            return None, (
                f"原保单{policy_no}当前为{policy.get('status')}，"
                "原保障已失效，新保障不能与之冲突，换签不予生效"
            )
        new_no = str(entry.get("新保险单号") or "")
        if self.find_policy(new_no) is not None:
            return None, f"新保险单号「{new_no}」已被使用"
        effective = str(entry.get("生效日期") or "").strip() or datetime.date.today().isoformat()
        entry["生效日期"] = effective
        # 同步已投保记录：原保单到期，按换签记录签发新保单
        policy["status"] = "已到期"
        policy["pending"] = False
        rows = self._policies()
        rows.append({
            "id": max((int(row.get("id", 0)) for row in rows), default=0) + 1,
            "保险单号": new_no,
            "承保文物": entry.get("承保文物", ""),
            "保额": policy.get("保额", ""),
            "保险期限": policy.get("保险期限", ""),
            "承保公司": entry.get("新承保公司", ""),
            "登记日期": effective,
            "借出回执": "",
            "借出交接": "",
            "保险状态": "续保换签",
            "备注说明": f"由承保更换记录{entry.get('更换单号')}换签生成，原保单{policy_no}",
            "status": "已投保",
            "pending": True,
            "abnormal": False,
        })
        entry["status"] = "已生效"
        entry["pending"] = False
        entry["abnormal"] = False
        return entry, (
            f"{self.ENTITY}{entry.get('更换单号')}已确认承保："
            f"原保单{policy_no}已到期，新保单{new_no}已投保"
        )

    def _void(self, entry: dict[str, Any]) -> tuple:
        if entry.get("status") in ("已生效", "已作废"):
            return None, f"更换记录{entry.get('更换单号')}已{entry.get('status')}，不能作废"
        entry["status"] = "已作废"
        entry["pending"] = False
        entry["abnormal"] = True
        return entry, f"{self.ENTITY}已作废更换"
