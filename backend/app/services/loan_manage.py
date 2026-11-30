"""loan_manage领域服务"""
from __future__ import annotations
import datetime
from typing import Any
from app.services.base import BaseModuleService
from app.store import store

class LoanManageService(BaseModuleService):
    MODULE = "loan_manage"
    ENTITY = "借展单"
    OPERATION_TERM = "审批借展"
    LIST_FIELDS = ["借展单位", "借展文物", "借展期限", "归还日期", "审批人员",
                   "借出回执", "签收保单号", "签收日期", "待核换签",
                   "展后状态", "借展状态", "备注说明"]
    REQUIRED_FIELDS = ["借展单位", "借展文物", "借展期限"]
    STATUS_ORDER = ["草稿", "待审批", "待签收", "借出中", "已归还"]
    ACTION_RULES = {"审批借展": "待签收", "签收交接": "借出中", "延期处理": "待审批", "确认归还": "已归还"}
    NEGATIVE_ACTIONS = []

    # 回执与签收信息由签收交接时系统签发，登记借展单时不允许自带
    SYSTEM_FIELDS = ("借出回执", "签收保单号", "签收日期", "待核换签")

    def _pending_changes(self, relic_name: str) -> list[dict[str, Any]]:
        return [
            row for row in store.rows("insurance_change")
            if row.get("承保文物") == relic_name and row.get("status") == "待核保"
        ]

    def _active_policy(self, relic_name: str) -> dict[str, Any] | None:
        rows = [
            row for row in store.rows("insurance")
            if row.get("承保文物") == relic_name and row.get("status") == "已投保"
        ]
        if not rows:
            return None
        return max(rows, key=lambda row: int(row.get("id", 0)))

    def overdue_loans(self) -> list[dict[str,Any]]:
        rows = store.rows(self.MODULE)
        overdue = []
        for row in rows:
            if row.get("status")=="借出中":
                overdue.append({"id":row["id"],"relic":row.get("借展文物"),"return_date":row.get("归还日期","")})
        return overdue

    def unit_summary(self) -> dict[str,int]:
        rows = store.rows(self.MODULE)
        s: dict[str,int] = {}
        for row in rows:
            u = row.get("借展单位","未知"); s[u]=s.get(u,0)+1
        return dict(sorted(s.items(),key=lambda kv:-kv[1]))

    def check_insurance_active(self, relic_name:str) -> bool:
        return self._active_policy(relic_name) is not None

    def handover_context(self, relic_name: str) -> dict[str, Any]:
        """借展签收所依据的保险上下文：当前有效保单与待核保换签。"""
        policy = self._active_policy(relic_name)
        pending = self._pending_changes(relic_name)
        return {
            "active_policy": policy.get("保险单号") if policy else "",
            "pending_changes": [row.get("更换单号") for row in pending],
            "signable": policy is not None and not pending,
        }

    def create_entry(self, values: dict[str, Any]) -> tuple:
        if any(str(values.get(field) or "").strip() for field in ("借出回执", "签收保单号")):
            return None, ["借出回执与签收保单号由签收交接时系统签发，新借展不能沿用已签旧回执"]
        values = dict(values)
        for field in self.SYSTEM_FIELDS:
            values[field] = ""
        return super().create_entry(values)

    def list_entries(self, **kwargs: Any) -> tuple:
        items, total = super().list_entries(**kwargs)
        annotated = []
        for row in items:
            row = dict(row)
            if row.get("status") == "待签收":
                pending = self._pending_changes(str(row.get("借展文物") or ""))
                row["待核换签"] = "、".join(str(item.get("更换单号") or "") for item in pending)
            elif row.get("status") in ("草稿", "待审批"):
                row["待核换签"] = ""
            annotated.append(row)
        return annotated, total

    def run_action(self, entry_id:int, action:str) -> tuple:
        entry = store.find(self.MODULE, entry_id)
        if entry is None: return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        if action == "审批借展":
            return self._approve(entry)
        if action == "签收交接":
            return self._sign(entry)
        if action == "确认归还" and entry.get("status") != "借出中":
            return None, f"借展单当前为{entry.get('status')}，仅借出中可确认归还"
        target = self.ACTION_RULES.get(action)
        if target is None: return None, f"动作「{action}」不属于{self.MODULE}可执行范围"
        entry["status"]=target; entry["pending"]=target!=self.STATUS_ORDER[-1]
        entry["abnormal"]=action in self.NEGATIVE_ACTIONS
        return entry, f"{self.ENTITY}已{action}"

    @staticmethod
    def _append_token(existing: Any, token: str, sep: str) -> str:
        parts = [part for part in str(existing or "").split(sep) if part]
        if token not in parts:
            parts.append(token)
        return sep.join(parts)

    def _approve(self, entry: dict[str, Any]) -> tuple:
        if entry.get("status") not in ("草稿", "待审批"):
            return None, f"借展单当前为{entry.get('status')}，不能审批借展"
        if str(entry.get("借出回执") or "").strip():
            return None, "新借展资格不能沿用已签旧回执，须重新签收交接"
        relic = entry.get("借展文物","")
        if not self.check_insurance_active(relic):
            return None, f"文物「{relic}」尚未投保请先在保险登记模块完成投保后再审批借展"
        entry["status"] = "待签收"; entry["pending"] = True; entry["abnormal"] = False
        return entry, f"{self.ENTITY}已审批借展，待接收单位签收交接"

    def _sign(self, entry: dict[str, Any]) -> tuple:
        if entry.get("status") != "待签收":
            return None, f"借展单当前为{entry.get('status')}，仅待签收可签收交接"
        relic = str(entry.get("借展文物") or "")
        # 依据承保更换记录决定能否继续签收：有待核保换签的交接先挂起
        pending = self._pending_changes(relic)
        if pending:
            change_nos = "、".join(str(item.get("更换单号") or "") for item in pending)
            entry["待核换签"] = change_nos
            return None, f"承保更换记录{change_nos}仍待核保，核保生效后才能签收交接"
        if str(entry.get("借出回执") or "").strip():
            return None, "借出回执由签收交接时系统签发，不能沿用已签旧回执"
        # 同一交接只使用一份已核有效的保障
        policy = self._active_policy(relic)
        if policy is None:
            return None, f"文物「{relic}」没有已核有效的保单，不能签收交接"
        loan_id = int(entry.get("id", 0))
        receipt = f"RCPT-{loan_id:04d}"
        today = datetime.date.today().isoformat()
        entry["借出回执"] = receipt
        entry["签收保单号"] = policy.get("保险单号", "")
        entry["签收日期"] = today
        entry["待核换签"] = ""
        entry["status"] = "借出中"; entry["pending"] = True; entry["abnormal"] = False
        # 签收结果回写保险待办：保单留存借出依据（多次交接逐笔累加），换签记录闭环
        handover = f"借展单#{loan_id}·{entry.get('借展单位', '')}"
        policy["借出回执"] = self._append_token(policy.get("借出回执"), receipt, "、")
        policy["借出交接"] = self._append_token(policy.get("借出交接"), handover, "；")
        for change in store.rows("insurance_change"):
            if (
                change.get("承保文物") == relic
                and change.get("新保险单号") == policy.get("保险单号")
                and change.get("status") == "已生效"
            ):
                note = f"借展单#{loan_id}已凭新保单签收，回执{receipt}"
                old_note = str(change.get("备注说明") or "")
                if note not in old_note:
                    change["备注说明"] = f"{old_note}；{note}" if old_note else note
        return entry, (
            f"已签收交接，签出回执{receipt}（保单{policy.get('保险单号')}），"
            "签收结果已回写保险登记"
        )
