"""导视系统领域服务：v2 装配点位、旧记录兼容、点位归属与应急换向。

v1.0 的 `安装点位` 是自由文本，同名入口在不同场馆无法区分。v2 把点位拆成
`场馆名称 + 点位名称`，并保留 `旧点位文本`；所有换向/安装动作都按场馆作用域
执行，避免事故单改到另一馆的同名入口。
"""
from __future__ import annotations

from typing import Any

from app.services import exhibition
from app.services.base import BaseModuleService
from app.store import store


class SignageService(BaseModuleService):
    MODULE = "signage"
    ENTITY = "导视牌"
    OPERATION_TERM = "确认导视"
    LIST_FIELDS = [
        "指示内容", "安装点位", "尺寸规格", "发光类型", "场馆名称", "点位名称",
        "点位版本", "归属状态", "指示方向", "旧点位文本", "换向状态", "原安装单号",
        "登记编号", "负责人", "生效版本", "备注说明",
    ]
    REQUIRED_FIELDS = ["指示内容", "安装点位", "尺寸规格"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"确认导视": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = []
    RELATED_MODULES = ["electrical", "booth"]

    # ---------- 基础校验 ----------

    def validate_entry(self, values: dict[str, Any]) -> list[str]:
        errors: list[str] = []
        location = str(values.get("安装点位", "")).strip()
        venue = str(values.get("场馆名称", "")).strip()
        point = str(values.get("点位名称", "")).strip()
        # 未声明版本时：带 v2 字段按 v2 校验，只有旧字段则按 v1 兼容放行。
        version = str(values.get("点位版本", "")).strip()
        if not version:
            version = exhibition.SIGNAGE_POINT_VERSION if (venue or point) else "v1.0"

        if version == exhibition.SIGNAGE_POINT_VERSION:
            if not venue:
                errors.append("v2 导视牌必须填写场馆名称，才能区分同名入口")
                return errors
            if not point:
                point = exhibition._normalize_point_name(location)
                if not point:
                    errors.append("v2 导视牌必须填写点位名称")
                    return errors
            # 点位按「场馆 + 点位名」唯一；两个场馆各自登记同名入口是允许的，
            # 只有同一场馆内重复占用同一点位才拒绝。
            for s in store.rows(self.MODULE):
                if s.get("status") == "已撤回":
                    continue
                if str(s.get("场馆名称", "")) == venue and str(s.get("点位名称", "")) == point:
                    errors.append(f"{venue} 的安装点位 {point} 已被占用")
                    break
            return errors

        # v1 兼容：仍按旧文本查重，但显式提供场馆时只在本场馆内比较。
        if location:
            for s in store.rows(self.MODULE):
                if s.get("status") == "已撤回":
                    continue
                if str(s.get("安装点位", "")) != location:
                    continue
                same_venue = (
                    not venue
                    or str(s.get("场馆名称", "")) == venue
                    or str(s.get("场馆名称", "")) == ""
                )
                if same_venue:
                    errors.append(f"安装点位 {location} 已被占用")
                    break
        return errors

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        normalized = dict(values)
        # 兼容旧表单别名：只补字段，不改调用方传进来的原始键。
        normalized["场馆名称"] = (
            str(values.get("场馆名称", "")).strip()
            or exhibition._pick(values, exhibition.VENUE_FIELD_ALIASES))
        normalized["点位名称"] = (
            str(values.get("点位名称", "")).strip()
            or exhibition._pick(values, exhibition.POINT_FIELD_ALIASES))
        if "安装点位" not in normalized:
            normalized["安装点位"] = normalized["点位名称"]
        # 未声明版本时：带场馆/点位字段按 v2 建档，只有旧字段仍按 v1 记录落库，
        # 之后由迁移接口补齐 v2 字段，保证旧表单/旧数据继续可用。
        version = str(normalized.get("点位版本", "")).strip() or (
            exhibition.SIGNAGE_POINT_VERSION
            if (normalized["场馆名称"] or normalized["点位名称"])
            else "v1.0"
        )
        normalized["点位版本"] = version
        if version == exhibition.SIGNAGE_POINT_VERSION:
            legacy = str(normalized.get("旧点位文本", "")).strip()
            location = str(normalized.get("安装点位", "")).strip()
            point = str(normalized.get("点位名称", "")).strip()
            if not point and location:
                point = exhibition._normalize_point_name(location)
                normalized["点位名称"] = point
            if location and not legacy:
                normalized["旧点位文本"] = location
            normalized.setdefault("归属状态", "已核对")
            normalized.setdefault("指示方向", "正向")
            normalized.setdefault("换向状态", "正常")
            normalized.setdefault("生效版本", exhibition.SIGNAGE_POINT_VERSION)

        # 先完成校验，再补建/关联 v2 点位；否则自动补建的点位会被查重当成本次重名。
        entry, errors = super().create_entry(normalized)
        if errors:
            return entry, errors

        if entry is not None and entry.get("点位版本") == exhibition.SIGNAGE_POINT_VERSION:
            venue = str(entry.get("场馆名称", ""))
            point = str(entry.get("点位名称", ""))
            legacy = str(entry.get("旧点位文本", ""))
            if venue and point:
                point_row = exhibition.find_point(venue, point)
                if point_row is None:
                    # 未显式登记点位时按牌补一条 v2 点位，回执仍能按场馆区分同名入口。
                    new_point_id = store.next_id("signage_point")
                    point_row = {
                        "id": new_point_id,
                        "status": "已确认",
                        "pending": False,
                        "abnormal": False,
                        "场馆名称": venue,
                        "点位名称": point,
                        "点位版本": exhibition.SIGNAGE_POINT_VERSION,
                        "归属状态": entry.get("归属状态", "已核对"),
                        "关联导视牌": entry.get("登记编号", ""),
                        "旧点位文本": legacy or str(entry.get("安装点位", "")),
                        "登记编号": f"SPNT-{new_point_id:04d}",
                        "负责人": entry.get("负责人", ""),
                        "生效版本": exhibition.SIGNAGE_POINT_VERSION,
                        "备注说明": "随导视牌登记自动补建",
                    }
                    store.rows("signage_point").append(point_row)
                elif not point_row.get("关联导视牌"):
                    point_row["关联导视牌"] = entry.get("登记编号", "")
                if not entry.get("旧点位文本") and point_row.get("旧点位文本"):
                    entry["旧点位文本"] = point_row["旧点位文本"]
            store.event_log.record(
                module=self.MODULE, entry_id=int(entry["id"]), action="按v2点位登记",
                after=dict(entry),
                extra={"venue": entry.get("场馆名称", ""), "point": entry.get("点位名称", "")},
            )
            store.rebuild_indices()
        return entry, errors

    def validate_action(self, entry_id: int, action: str) -> tuple[bool, str]:
        if action in ("确认导视", "提交确认"):
            entry = store.find(self.MODULE, entry_id)
            if entry is None:
                return False, "导视牌不存在"
            if action == "确认导视":
                if not str(entry.get("场馆名称", "")).strip() or not str(entry.get("点位名称", "")).strip():
                    return False, "导视牌尚未落到具体场馆点位，不能确认"
                if str(entry.get("归属状态", "")) != "已核对":
                    return False, "导视牌归属未核对，不能确认，请先补归属"
        return True, ""

    # ---------- 迁移 / 回执 / 换向 ----------

    def migrate_points(self, dry_run: bool = False) -> dict[str, Any]:
        return exhibition.migrate_signage_points(dry_run=dry_run)

    def point_receipt(self, venue_name: str = "", point_name: str = "") -> dict[str, Any]:
        return exhibition.signage_point_receipt(venue_name, point_name)

    def legacy_receipt(self, reg_no: str) -> dict[str, Any]:
        return exhibition.signage_legacy_receipt(reg_no)

    def confirm_ownership(self, signage_id: int, venue_name: str, point_name: str = "") -> dict[str, Any]:
        return exhibition.confirm_point_ownership(signage_id, venue_name, point_name)

    def create_redirect(self, incident_id: int, **kwargs: Any) -> dict[str, Any]:
        return exhibition.create_emergency_redirect(incident_id, **kwargs)

    def revoke_redirect(self, redirect_id: int) -> dict[str, Any]:
        return exhibition.revoke_redirect(redirect_id)

    def deploy_receipt(self) -> dict[str, Any]:
        return exhibition.signage_deploy_receipt()

    def domain_snapshot(self) -> dict[str, Any]:
        base = super().domain_snapshot()
        rows = store.rows(self.MODULE)
        by_type: dict[str, int] = {}
        for r in rows:
            t = str(r.get("发光类型", ""))
            by_type[t] = by_type.get(t, 0) + 1
        base["by_light_type"] = by_type
        base["v1_records"] = [
            {"id": r.get("id"), "登记编号": r.get("登记编号", "")}
            for r in rows if str(r.get("点位版本", "v1.0")) != exhibition.SIGNAGE_POINT_VERSION
        ]
        base["pending_owner"] = [
            {"id": r.get("id"), "登记编号": r.get("登记编号", ""),
             "旧点位文本": r.get("旧点位文本", r.get("安装点位", ""))}
            for r in rows if str(r.get("归属状态", "")) != "已核对"
        ]
        base["points"] = [
            {"场馆名称": p.get("场馆名称", ""), "点位名称": p.get("点位名称", ""),
             "点位版本": p.get("点位版本", ""), "归属状态": p.get("归属状态", ""),
             "登记编号": p.get("登记编号", "")}
            for p in store.rows("signage_point")
        ]
        return base


class SignagePointService(BaseModuleService):
    """v2 场馆点位：同一入口名可在不同场馆分别登记。"""

    MODULE = "signage_point"
    ENTITY = "场馆点位"
    OPERATION_TERM = "确认点位"
    LIST_FIELDS = [
        "场馆名称", "点位名称", "点位版本", "归属状态", "关联导视牌", "旧点位文本",
        "登记编号", "负责人", "生效版本", "备注说明",
    ]
    REQUIRED_FIELDS = ["场馆名称", "点位名称"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"确认点位": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = []
    RELATED_MODULES = ["signage"]

    def validate_entry(self, values: dict[str, Any]) -> list[str]:
        errors: list[str] = []
        venue = str(values.get("场馆名称", "")).strip()
        point = str(values.get("点位名称", "")).strip()
        if not venue:
            errors.append("场馆名称不能为空")
        if not point:
            errors.append("点位名称不能为空")
        if venue and point:
            existing = exhibition.find_point(venue, point)
            if existing is not None:
                errors.append(f"{venue} 的点位 {point} 已登记")
            # 同名入口在其他场馆存在是允许的，这里不能拦。
        return errors

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        normalized = dict(values)
        normalized.setdefault("点位版本", exhibition.SIGNAGE_POINT_VERSION)
        normalized.setdefault("归属状态", "已核对")
        normalized.setdefault("旧点位文本", str(values.get("旧点位文本", "")).strip())
        normalized.setdefault("生效版本", exhibition.SIGNAGE_POINT_VERSION)
        return super().create_entry(normalized)


class SignageInstallService(BaseModuleService):
    """导视安装单：v2 安装必须关联原安装单号，同点位在途安装不可重复。"""

    MODULE = "signage_install"
    ENTITY = "导视安装单"
    OPERATION_TERM = "确认安装"
    LIST_FIELDS = [
        "安装单号", "场馆名称", "点位名称", "导视牌编号", "安装版本", "原安装单号",
        "归属核对", "安装状态", "临时换向", "旧点位文本",
        "登记编号", "负责人", "生效版本", "备注说明",
    ]
    REQUIRED_FIELDS = ["安装单号", "场馆名称", "点位名称", "安装版本"]
    STATUS_ORDER = ["草稿", "待确认", "提交中", "已确认", "已撤回"]
    ACTION_RULES = {"确认安装": "已确认", "提交确认": "待确认", "撤回安装": "已撤回"}
    NEGATIVE_ACTIONS = []
    RELATED_MODULES = ["signage", "signage_point", "signage_redirect"]

    def validate_entry(self, values: dict[str, Any]) -> list[str]:
        errors: list[str] = []
        version = str(values.get("安装版本", "")).strip()
        venue = str(values.get("场馆名称", "")).strip()
        point = str(values.get("点位名称", "")).strip()
        original_no = str(values.get("原安装单号", "")).strip()
        sign_no = str(values.get("导视牌编号", "")).strip()

        if not venue or not point:
            errors.append("安装单必须写明场馆名称和点位名称")
        if version == exhibition.SIGNAGE_POINT_VERSION:
            if not original_no:
                errors.append("v2 安装单必须关联原安装单号")
            else:
                original = _find_install(original_no)
                if original is None:
                    errors.append(f"原安装单号 {original_no} 不存在")
                elif str(original.get("安装单号", "")) == str(values.get("安装单号", "")):
                    errors.append("原安装单号不能指向自己")
                elif str(original.get("场馆名称", "")) != venue or str(original.get("点位名称", "")) != point:
                    errors.append("原安装单号与场馆/点位不匹配，不能跨点位续办")

        if venue and point:
            for other in store.rows(self.MODULE):
                if other.get("status") in ("已撤回", "已确认"):
                    continue
                if str(other.get("场馆名称", "")) == venue and str(other.get("点位名称", "")) == point:
                    errors.append(f"{venue} 点位 {point} 已有在途安装单 {other.get('安装单号', '')}")
                    break

        if sign_no:
            sign = next((s for s in store.rows("signage")
                         if str(s.get("登记编号", "")) == sign_no), None)
            if sign is None:
                errors.append(f"导视牌编号 {sign_no} 不存在")
            elif venue and str(sign.get("场馆名称", "")) != venue:
                errors.append(f"导视牌 {sign_no} 不属于 {venue}")
        return errors

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        normalized = dict(values)
        normalized.setdefault("安装状态", "待确认")
        normalized.setdefault("登记编号", normalized.get("安装单号", ""))
        normalized.setdefault("生效版本", normalized.get("安装版本", "v1.0"))
        normalized.setdefault(
            "归属核对", "已核对" if str(normalized.get("安装版本", "")) == exhibition.SIGNAGE_POINT_VERSION else "未核对")
        entry, errors = super().create_entry(normalized)
        if entry is not None:
            # 安装单登记即进入待确认，和「安装状态」字段保持一致。
            entry["status"] = str(entry.get("安装状态", "待确认"))
            entry["pending"] = entry["status"] != "已确认"
            store.event_log.record(
                module=self.MODULE, entry_id=int(entry["id"]), action="登记安装单",
                after=dict(entry),
                extra={"venue": entry.get("场馆名称", ""), "point": entry.get("点位名称", ""),
                       "original_install_no": entry.get("原安装单号", "")},
            )
            store.rebuild_indices()
        return entry, errors

    def validate_action(self, entry_id: int, action: str) -> tuple[bool, str]:
        install = store.find(self.MODULE, entry_id)
        if install is None:
            return False, "安装单不存在"
        if action == "确认安装":
            venue = str(install.get("场馆名称", ""))
            point = str(install.get("点位名称", ""))
            sign_no = str(install.get("导视牌编号", ""))
            sign = next((s for s in store.rows("signage")
                         if str(s.get("登记编号", "")) == sign_no), None)
            if sign is None:
                return False, f"导视牌 {sign_no} 不存在，不能确认安装"
            if str(sign.get("场馆名称", "")) != venue or str(sign.get("点位名称", "")) != point:
                return False, "安装单与导视牌的场馆/点位不一致，不能确认"
            if str(sign.get("归属状态", "")) != "已核对":
                return False, "导视牌归属未核对，不能确认安装，请先补归属"
            if str(install.get("安装版本", "")) == exhibition.SIGNAGE_POINT_VERSION:
                if not str(install.get("原安装单号", "")).strip():
                    return False, "v2 安装确认必须关联原安装单号"
        return True, ""

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        install = store.find(self.MODULE, entry_id)
        if install is None:
            return None, "安装单不存在"
        entry, message = super().run_action(entry_id, action)
        if entry is None:
            return entry, message
        if action == "确认安装":
            entry["安装状态"] = "已确认"
            # 确认安装只影响本安装单绑定的这块牌，同名另一馆的牌保持原状态。
            sign = next((s for s in store.rows("signage")
                         if str(s.get("登记编号", "")) == str(entry.get("导视牌编号", ""))), None)
            if sign is not None:
                store.event_log.record(
                    module="signage", entry_id=int(sign.get("id", 0)), action="安装确认续办",
                    after=dict(sign),
                    extra={"install_no": entry.get("安装单号", ""),
                           "venue": entry.get("场馆名称", ""),
                           "point": entry.get("点位名称", "")},
                )
        if action == "撤回安装":
            entry["安装状态"] = "已撤回"
        store.rebuild_indices()
        return entry, message

    def continue_install(self, entry_id: int, direction: str = "") -> dict[str, Any]:
        """从旧安装单续办：确认旧单并落一张 v2 安装单，只作用于本单点位。"""
        return exhibition.continue_signage_install(entry_id, direction=direction)


class SignageRedirectService(BaseModuleService):
    """应急换向单：撤销临时换向时只恢复绑定的那一块牌。"""

    MODULE = "signage_redirect"
    ENTITY = "应急换向单"
    OPERATION_TERM = "撤销换向"
    LIST_FIELDS = [
        "场馆名称", "点位名称", "导视牌编号", "原安装单号", "事故单号",
        "指示方向", "临时换向", "撤销状态",
        "登记编号", "负责人", "生效版本", "备注说明",
    ]
    REQUIRED_FIELDS = ["场馆名称", "点位名称", "导视牌编号", "原安装单号"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"撤销换向": "已撤回", "提交确认": "待确认"}
    NEGATIVE_ACTIONS = []
    RELATED_MODULES = ["signage", "signage_install", "incident"]

    def validate_entry(self, values: dict[str, Any]) -> list[str]:
        errors: list[str] = []
        venue = str(values.get("场馆名称", "")).strip()
        point = str(values.get("点位名称", "")).strip()
        original_no = str(values.get("原安装单号", "")).strip()
        if not venue or not point:
            errors.append("换向单必须写明场馆名称和点位名称")
        if not original_no:
            errors.append("v2 应急换向必须关联原安装单号")
        else:
            original = _find_install(original_no)
            if original is None:
                errors.append(f"原安装单号 {original_no} 不存在")
            elif str(original.get("场馆名称", "")) != venue or str(original.get("点位名称", "")) != point:
                errors.append("原安装单号与场馆/点位不匹配，不能跨牌换向")
        return errors

    def validate_action(self, entry_id: int, action: str) -> tuple[bool, str]:
        if action == "撤销换向":
            redirect = store.find(self.MODULE, entry_id)
            if redirect is None:
                return False, "换向单不存在"
            if str(redirect.get("临时换向", "")) != "是":
                return False, "只有临时换向可以撤销"
        return True, ""

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        if action == "撤销换向":
            result = exhibition.revoke_redirect(entry_id)
            if not result["ok"]:
                return None, result["reason"]
            return store.find(self.MODULE, entry_id), result["reason"]
        return super().run_action(entry_id, action)


def _find_install(no: str) -> dict[str, Any] | None:
    for row in store.rows("signage_install"):
        if no in (str(row.get("安装单号", "")), str(row.get("登记编号", ""))):
            return row
    return None
