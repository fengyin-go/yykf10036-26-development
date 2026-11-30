"""insurance领域服务"""
from __future__ import annotations
from typing import Any
from app.services.base import BaseModuleService
from app.store import store

class InsuranceService(BaseModuleService):
    MODULE = "insurance"
    ENTITY = "保险单"
    OPERATION_TERM = "确认投保"
    LIST_FIELDS = ["保险单号", "承保文物", "保额", "保险期限", "承保公司", "登记日期",
                   "借出回执", "借出交接", "保险状态", "备注说明"]
    REQUIRED_FIELDS = ["保险单号", "承保文物", "保额"]
    STATUS_ORDER = ["草稿", "待确认", "已投保", "已到期"]
    # 续保办理不直接改保单状态，由 run_action 生成承保更换记录，核保生效时统一换签
    ACTION_RULES = {"确认投保": "已投保", "终止保险": "已到期"}
    NEGATIVE_ACTIONS = []

    # 借出回执、借出交接由借展签收时系统回写，登记保单时不允许自带
    SYSTEM_FIELDS = ("借出回执", "借出交接")

    def create_entry(self, values: dict[str, Any]) -> tuple:
        values = dict(values)
        for field in self.SYSTEM_FIELDS:
            values[field] = ""
        return super().create_entry(values)

    def get_insurances_by_relic(self, relic_name:str) -> list[dict[str,Any]]:
        rows = store.rows(self.MODULE)
        return [row for row in rows if row.get("承保文物")==relic_name]

    def total_coverage(self) -> dict[str,Any]:
        rows = store.rows(self.MODULE)
        total = len(rows); active = sum(1 for row in rows if row.get("status")=="已投保")
        total_amount = sum(float(row.get("保额",0)) for row in rows)
        return {"total_policies":total,"active":active,"total_coverage":total_amount}

    def check_expiring(self) -> list[dict[str,Any]]:
        rows = store.rows(self.MODULE)
        warning = []
        for row in rows:
            if row.get("status")=="已投保":
                period = str(row.get("保险期限",""))
                warning.append({"id":row["id"],"relic":row.get("承保文物"),"period":period})
        return warning

    def _spawn_renewal_change(self, entry: dict[str, Any]) -> tuple:
        """续保办理：为已投保保单生成承保更换记录（草稿），保单维持已投保。

        续保变更不再直接改动保单状态，核保生效时由承保更换记录统一换签，
        避免保险页已失效而借展页仍可交接的不一致。
        """
        policy_no = str(entry.get("保险单号") or "")
        if entry.get("status") != "已投保":
            return None, f"保险单{policy_no}当前为{entry.get('status')}，仅已投保保单可办理续保"
        change_rows = store.rows("insurance_change")
        existing = [
            row for row in change_rows
            if row.get("原保险单号") == policy_no and row.get("status") in ("草稿", "待核保")
        ]
        if existing:
            return None, (
                f"保险单{policy_no}已存在进行中的更换记录{existing[0].get('更换单号')}，"
                "请在承保更换页继续办理"
            )
        next_id = max((int(row.get("id", 0)) for row in change_rows), default=0) + 1
        change_no = f"CHG-{next_id:04d}"
        while any(row.get("更换单号") == change_no for row in change_rows):
            next_id += 1
            change_no = f"CHG-{next_id:04d}"
        policy_nos = {row.get("保险单号") for row in store.rows(self.MODULE)}
        new_no = f"{policy_no}-R"
        seq = 2
        while new_no in policy_nos:
            new_no = f"{policy_no}-R{seq}"
            seq += 1
        change_rows.append({
            "id": next_id,
            "更换单号": change_no,
            "承保文物": entry.get("承保文物", ""),
            "原保险单号": policy_no,
            "原承保公司": entry.get("承保公司", ""),
            "新保险单号": new_no,
            "新承保公司": entry.get("承保公司", ""),
            "生效日期": "",
            "更换状态": "续保换签",
            "备注说明": f"由保险单{policy_no}续保办理生成；变更承保公司请在承保更换页另行登记",
            "status": "草稿",
            "pending": True,
            "abnormal": False,
        })
        return entry, (
            f"已生成承保更换记录{change_no}（草稿），保险单{policy_no}维持已投保，"
            "核保生效后自动换签"
        )

    def run_action(self, entry_id:int, action:str) -> tuple:
        entry = store.find(self.MODULE, entry_id)
        if entry is None: return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        if action == "确认投保":
            relic_name = entry.get("承保文物","")
            reg_rows = store.rows("relic_registry")
            if not any(r.get("文物名称")==relic_name and r.get("status")=="已登记" for r in reg_rows):
                return None, f"文物「{relic_name}」尚未完成登记必须是已登记文物才能投保"
        if action == "续保办理":
            return self._spawn_renewal_change(entry)
        target = self.ACTION_RULES.get(action)
        if target is None: return None, f"动作「{action}」不属于{self.MODULE}可执行范围"
        entry["status"] = target; entry["pending"] = target != self.STATUS_ORDER[-1]
        entry["abnormal"] = action in self.NEGATIVE_ACTIONS
        return entry, f"{self.ENTITY}已{action}"
