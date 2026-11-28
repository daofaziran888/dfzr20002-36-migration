"""导视点位 v2 迁移与应急换向的确定性业务测试。

覆盖需求中的关键冲突：
1. v1 旧导视记录迁移到 v2，保留旧点位文本。
2. 两个场馆各自登记同名入口，归属按场馆区分。
3. 场馆点位回执写明归属、登记编号和旧点位文本。
4. 归属未核对的旧牌不能被事故单换向。
5. v2 应急换向必须关联原安装单号。
6. A 馆东入口旧安装在途时，换向与安装冲突的续办路径。
7. 从事故单和旧安装单分别续办，撤销临时换向不影响 B 馆同名入口。
"""
import copy
import sys
import unittest

import os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.services import exhibition
from app.store import store

A馆 = "A馆主展厅"
B馆 = "B馆多功能厅"


def reset_store() -> None:
    """每个用例前把内存仓库恢复到种子状态，避免用例互相污染。"""
    from app.seed import SEED_ROWS

    store._tables = {name: [dict(row) for row in rows] for name, rows in SEED_ROWS.items()}
    store._id_counters = {
        name: (max(int(row.get("id", 0)) for row in rows) if rows else 0)
        for name, rows in store._tables.items()
    }
    store.event_log.entries = []
    store.rebuild_indices()


def sign_by_reg(reg_no: str) -> dict:
    for row in store.rows("signage"):
        if str(row.get("登记编号", "")) == reg_no:
            return row
    raise AssertionError(f"导视牌 {reg_no} 不存在")


class TestLegacyMigration(unittest.TestCase):
    def setUp(self):
        reset_store()

    def test_migrate_upgrades_records_and_keeps_legacy_text(self):
        result = exhibition.migrate_signage_points()
        self.assertTrue(result["ok"], result.get("reason"))
        self.assertEqual(result["migrated_count"], 4)

        sign = sign_by_reg("SIGN-0001")
        self.assertEqual(sign["点位版本"], "v2")
        self.assertEqual(sign["场馆名称"], A馆)
        self.assertEqual(sign["点位名称"], "东入口")
        # 迁移后旧点位文本必须保留，回执才能追溯。
        self.assertEqual(sign["旧点位文本"], "A馆入口左侧")
        self.assertEqual(sign["安装点位"], "A馆入口左侧")

    def test_migration_is_idempotent(self):
        exhibition.migrate_signage_points()
        second = exhibition.migrate_signage_points()
        self.assertEqual(second["migrated_count"], 0)
        self.assertEqual(len(second["already_v2"]), 4)

    def test_dry_run_does_not_change_records(self):
        exhibition.migrate_signage_points(dry_run=True)
        self.assertEqual(sign_by_reg("SIGN-0001")["点位版本"], "v1.0")

    def test_ambiguous_legacy_record_stays_pending_owner(self):
        sign_by_reg("SIGN-0001")["场馆名称"] = ""
        sign_by_reg("SIGN-0001")["安装点位"] = "东入口"
        sign_by_reg("SIGN-0001")["旧点位文本"] = "东入口"
        result = exhibition.migrate_signage_points()
        self.assertFalse(result["ok"])
        self.assertEqual(result["pending_owner_count"], 1)
        self.assertEqual(result["pending_owner"][0]["登记编号"], "SIGN-0001")
        # 无法确定归属时不能升级为 v2，也不能擅自标记已核对。
        self.assertEqual(sign_by_reg("SIGN-0001")["点位版本"], "v1.0")
        self.assertEqual(sign_by_reg("SIGN-0001")["归属状态"], "未核对")


class TestSameNamePointInTwoVenues(unittest.TestCase):
    def setUp(self):
        reset_store()
        exhibition.migrate_signage_points()

    def test_both_venues_register_east_entrance(self):
        a_point = exhibition.find_point(A馆, "东入口")
        b_point = exhibition.find_point(B馆, "东入口")
        self.assertIsNotNone(a_point)
        self.assertIsNotNone(b_point)
        self.assertEqual(a_point["登记编号"], "SPNT-0001")
        self.assertEqual(b_point["登记编号"], "SPNT-0003")
        self.assertNotEqual(a_point["登记编号"], b_point["登记编号"])

    def test_point_name_only_is_rejected_as_ambiguous(self):
        result = exhibition.resolve_point(point_name="东入口")
        self.assertFalse(result["ok"])
        self.assertTrue(result["ambiguous"])
        self.assertEqual(len(result["candidates"]), 2)

    def test_point_receipt_is_scoped_to_venue(self):
        a_receipt = exhibition.signage_point_receipt(A馆, "东入口")
        b_receipt = exhibition.signage_point_receipt(B馆, "东入口")
        self.assertTrue(a_receipt["ok"])
        self.assertTrue(b_receipt["ok"])
        self.assertEqual(a_receipt["归属场馆"], A馆)
        self.assertEqual(b_receipt["归属场馆"], B馆)
        self.assertEqual(a_receipt["点位登记编号"], "SPNT-0001")
        self.assertEqual(b_receipt["点位登记编号"], "SPNT-0003")
        self.assertEqual(a_receipt["旧点位文本"], "A馆入口左侧")
        self.assertEqual(b_receipt["旧点位文本"], "B馆东侧入口")
        # 回执里的牌只能来自本场馆。
        self.assertEqual([s["登记编号"] for s in a_receipt["导视牌"]], ["SIGN-0001"])
        self.assertEqual([s["登记编号"] for s in b_receipt["导视牌"]], ["SIGN-0003"])

    def test_new_same_name_point_allowed_in_other_venue(self):
        service = __import__("app.services", fromlist=["service_for"]).service_for("signage")
        errors = service.validate_entry({
            "指示内容": "B馆西侧入口", "安装点位": "西入口", "尺寸规格": "900x450mm",
            "场馆名称": B馆, "点位名称": "西入口", "点位版本": "v2",
        })
        self.assertEqual(errors, [])

    def test_duplicate_point_within_same_venue_rejected(self):
        service = __import__("app.services", fromlist=["service_for"]).service_for("signage")
        errors = service.validate_entry({
            "指示内容": "重复东入口", "安装点位": "东入口", "尺寸规格": "900x450mm",
            "场馆名称": A馆, "点位名称": "东入口", "点位版本": "v2",
        })
        self.assertTrue(any("已被占用" in e for e in errors), errors)


class TestLegacyReceipt(unittest.TestCase):
    def setUp(self):
        reset_store()
        exhibition.migrate_signage_points()

    def test_legacy_receipt_by_sign_reg_no(self):
        receipt = exhibition.signage_legacy_receipt("SIGN-0001")
        self.assertTrue(receipt["ok"])
        self.assertEqual(receipt["登记编号"], "SIGN-0001")
        self.assertEqual(receipt["旧点位文本"], "A馆入口左侧")
        self.assertEqual(receipt["导视牌"]["安装点位"], "A馆入口左侧")

    def test_legacy_receipt_by_install_no(self):
        receipt = exhibition.signage_legacy_receipt("SIGNI-0001")
        self.assertTrue(receipt["ok"])
        self.assertEqual(receipt["安装单"]["安装单号"], "SIGNI-0001")
        self.assertEqual(receipt["旧点位文本"], "A馆入口左侧")

    def test_legacy_receipt_unknown_no(self):
        receipt = exhibition.signage_legacy_receipt("SIGN-9999")
        self.assertFalse(receipt["ok"])


class TestEmergencyRedirectGuards(unittest.TestCase):
    def setUp(self):
        reset_store()
        exhibition.migrate_signage_points()

    def test_redirect_without_venue_is_ambiguous(self):
        result = exhibition.create_emergency_redirect(
            2, point_name="东入口", original_install_no="SIGNI-0001")
        self.assertFalse(result["ok"])
        self.assertTrue(result.get("ambiguous"))
        self.assertEqual({c["场馆名称"] for c in result["candidates"]}, {A馆, B馆})

    def test_redirect_requires_original_install_no(self):
        result = exhibition.create_emergency_redirect(2, venue_name=A馆, point_name="东入口")
        self.assertFalse(result["ok"])
        self.assertIn("原安装单号", result["reason"])

    def test_redirect_rejects_unverified_legacy_sign(self):
        result = exhibition.create_emergency_redirect(
            2, venue_name=B馆, point_name="东入口", original_install_no="SIGNI-0002")
        self.assertFalse(result["ok"])
        self.assertIn("归属未核对", result["reason"])
        # 事故单不得改动旧牌。
        self.assertEqual(sign_by_reg("SIGN-0003")["换向状态"], "正常")

    def test_redirect_rejects_original_install_from_other_sign(self):
        result = exhibition.create_emergency_redirect(
            2, venue_name=A馆, point_name="东入口", original_install_no="SIGNI-0002")
        self.assertFalse(result["ok"])
        self.assertIn("不属于", result["reason"])


class TestEastEntranceIncidentFlow(unittest.TestCase):
    """A 厅事故班要求换向，此时 A 馆东入口旧安装确认仍在提交。"""

    def setUp(self):
        reset_store()
        exhibition.migrate_signage_points()

    def test_redirect_reports_in_flight_install_conflict(self):
        result = exhibition.create_emergency_redirect(
            2, venue_name=A馆, point_name="东入口",
            original_install_no="SIGNI-0001", direction="反向")
        self.assertTrue(result["ok"], result["reason"])
        self.assertIsNotNone(result["conflict"])
        self.assertEqual(result["conflict"]["install_no"], "SIGNI-0001")
        self.assertEqual(result["conflict"]["install_status"], "提交中")
        self.assertEqual(result["affected_signage"]["登记编号"], "SIGN-0001")
        # 只改 A 馆的牌。
        self.assertEqual(sign_by_reg("SIGN-0001")["换向状态"], "临时换向")
        self.assertEqual(sign_by_reg("SIGN-0003")["换向状态"], "正常")

    def test_other_in_flight_install_blocks_redirect(self):
        # A 馆东入口再挂一张在途安装单，换向不能顶替任何在途单。
        store.rows("signage_install").append({
            "id": 99, "status": "提交中", "pending": True, "abnormal": False,
            "安装单号": "SIGNI-0099", "场馆名称": A馆, "点位名称": "东入口",
            "导视牌编号": "SIGN-0001", "安装版本": "v2", "原安装单号": "SIGNI-0001",
            "归属核对": "已核对", "安装状态": "提交中", "临时换向": "否",
            "登记编号": "SIGNI-0099", "负责人": "陈设计", "生效版本": "v2",
            "备注说明": "测试在途",
        })
        result = exhibition.create_emergency_redirect(
            2, venue_name=A馆, point_name="东入口", original_install_no="SIGNI-0001")
        self.assertFalse(result["ok"])
        self.assertIn("在途安装单", result["reason"])
        self.assertEqual(result["conflicts"][0]["安装单号"], "SIGNI-0099")

    def test_continue_from_old_install_affects_only_a_hall(self):
        redirect = exhibition.create_emergency_redirect(
            2, venue_name=A馆, point_name="东入口",
            original_install_no="SIGNI-0001", direction="反向")
        self.assertTrue(redirect["ok"], redirect["reason"])

        result = exhibition.continue_signage_install(1, direction="反向")
        self.assertTrue(result["ok"], result["reason"])
        self.assertEqual(result["original_install"]["安装状态"], "已确认")
        self.assertEqual(result["install"]["安装版本"], "v2")
        self.assertEqual(result["install"]["原安装单号"], "SIGNI-0001")
        self.assertEqual(result["install"]["场馆名称"], A馆)
        self.assertEqual(result["install"]["点位名称"], "东入口")
        self.assertEqual(result["install"]["临时换向"], "是")
        self.assertEqual(result["install"]["旧点位文本"], "A馆入口左侧")

        # 续办不会在 B 馆生成任何单。
        b_installs = [
            i for i in store.rows("signage_install")
            if i.get("场馆名称") == B馆 and i.get("安装版本") == "v2"
        ]
        self.assertEqual(b_installs, [])

    def test_continue_is_idempotent(self):
        exhibition.create_emergency_redirect(
            2, venue_name=A馆, point_name="东入口", original_install_no="SIGNI-0001")
        first = exhibition.continue_signage_install(1)
        second = exhibition.continue_signage_install(1)
        self.assertTrue(first["ok"])
        self.assertTrue(second["ok"])
        self.assertTrue(second["idempotent"])
        self.assertEqual(first["install"]["安装单号"], second["install"]["安装单号"])

    def test_continue_requires_verified_ownership(self):
        result = exhibition.continue_signage_install(2)
        self.assertFalse(result["ok"])
        self.assertIn("归属未核对", result["reason"])

    def test_redirect_from_incident_and_install_cover_different_steps(self):
        """从事故单续办拿到换向回执，从旧安装单续办拿到 v2 安装单，互不覆盖。"""
        redirect = exhibition.create_emergency_redirect(
            2, venue_name=A馆, point_name="东入口", original_install_no="SIGNI-0001")
        self.assertTrue(redirect["ok"])
        install = exhibition.continue_signage_install(1)
        self.assertTrue(install["ok"])

        receipt = exhibition.continue_signage_install(1)
        self.assertTrue(receipt["idempotent"])

        # 两张单据都能反查到同一块牌和旧点位文本。
        self.assertEqual(redirect["affected_signage"]["登记编号"], "SIGN-0001")
        self.assertEqual(install["signage"]["登记编号"], "SIGN-0001")
        self.assertEqual(install["original_install"]["旧点位文本"], "A馆入口左侧")
        deploy = exhibition.signage_deploy_receipt()
        self.assertEqual(len(deploy["redirects"]), 1)
        self.assertEqual(deploy["redirects"][0]["原安装单号"], "SIGNI-0001")


class TestRevokeRedirectIsolation(unittest.TestCase):
    def setUp(self):
        reset_store()
        exhibition.migrate_signage_points()

    def test_revoke_restores_only_a_hall(self):
        b_before = copy.deepcopy(sign_by_reg("SIGN-0003"))
        redirect = exhibition.create_emergency_redirect(
            2, venue_name=A馆, point_name="东入口", original_install_no="SIGNI-0001")
        self.assertTrue(redirect["ok"])

        revoke = exhibition.revoke_redirect(redirect["redirect"]["id"])
        self.assertTrue(revoke["ok"], revoke["reason"])
        self.assertEqual(sign_by_reg("SIGN-0001")["换向状态"], "正常")
        self.assertEqual(sign_by_reg("SIGN-0001")["指示方向"], "正向")
        self.assertEqual(sign_by_reg("SIGN-0003"), b_before)

    def test_revoke_cannot_touch_other_venue_sign(self):
        redirect = exhibition.create_emergency_redirect(
            2, venue_name=A馆, point_name="东入口", original_install_no="SIGNI-0001")
        # 篡改换向单指向 B 馆后，撤销必须被拒绝而不是误改 B 馆的牌。
        redirect_row = store.find("signage_redirect", redirect["redirect"]["id"])
        redirect_row["场馆名称"] = B馆
        redirect_row["导视牌编号"] = "SIGN-0003"
        revoke = exhibition.revoke_redirect(redirect_row["id"])
        self.assertFalse(revoke["ok"])
        self.assertEqual(sign_by_reg("SIGN-0001")["换向状态"], "临时换向")
        self.assertEqual(sign_by_reg("SIGN-0003")["换向状态"], "正常")

    def test_redirect_is_idempotent_for_same_incident_and_sign(self):
        first = exhibition.create_emergency_redirect(
            2, venue_name=A馆, point_name="东入口", original_install_no="SIGNI-0001")
        second = exhibition.create_emergency_redirect(
            2, venue_name=A馆, point_name="东入口", original_install_no="SIGNI-0001")
        self.assertTrue(first["ok"])
        self.assertTrue(second["ok"])
        self.assertTrue(second.get("idempotent"))
        self.assertEqual(len(store.rows("signage_redirect")), 1)
        self.assertEqual(first["redirect"]["登记编号"], second["redirect"]["登记编号"])

    def test_revoke_twice_rejected(self):
        redirect = exhibition.create_emergency_redirect(
            2, venue_name=A馆, point_name="东入口", original_install_no="SIGNI-0001")
        first = exhibition.revoke_redirect(redirect["redirect"]["id"])
        second = exhibition.revoke_redirect(redirect["redirect"]["id"])
        self.assertTrue(first["ok"])
        self.assertFalse(second["ok"])

    def test_ownership_supplement_then_redirect(self):
        """部署后补归属：B 馆旧单补完归属才能换向，且不影响 A 馆。"""
        supplement = exhibition.confirm_point_ownership(3, B馆, "东入口")
        self.assertTrue(supplement["ok"], supplement["reason"])
        self.assertEqual(sign_by_reg("SIGN-0003")["归属状态"], "已核对")
        self.assertEqual(sign_by_reg("SIGN-0003")["旧点位文本"], "B馆东侧入口")

        result = exhibition.create_emergency_redirect(
            2, venue_name=A馆, point_name="东入口", original_install_no="SIGNI-0001")
        self.assertTrue(result["ok"], result["reason"])
        self.assertEqual(sign_by_reg("SIGN-0003")["换向状态"], "正常")


if __name__ == "__main__":
    unittest.main(verbosity=2)


class TestV1FallbackCreate(unittest.TestCase):
    """旧表单只传 v1 字段时仍能登记，随后可被迁移补齐。"""

    def setUp(self):
        reset_store()

    def test_create_with_only_legacy_fields(self):
        from app.services import service_for

        service = service_for("signage")
        entry, errors = service.create_entry({
            "指示内容": "老入口临时导视", "安装点位": "A馆东侧入口",
            "尺寸规格": "600x300mm",
        })
        self.assertEqual(errors, [])
        self.assertIsNotNone(entry)
        self.assertEqual(entry["点位版本"], "v1.0")

        migrated = exhibition.migrate_signage_points()
        self.assertEqual(migrated["pending_owner_count"], 0)
        self.assertEqual(entry["点位版本"], "v2")
        self.assertEqual(entry["场馆名称"], A馆)
        self.assertEqual(entry["点位名称"], "东入口")
        self.assertEqual(entry["旧点位文本"], "A馆东侧入口")

    def test_create_v2_requires_venue(self):
        from app.services import service_for

        service = service_for("signage")
        _, errors = service.create_entry({
            "指示内容": "无场馆导视", "安装点位": "东入口", "尺寸规格": "600x300mm",
            "点位版本": "v2",
        })
        self.assertTrue(any("场馆名称" in e for e in errors), errors)

    def test_create_v2_sign_registers_point_receipt(self):
        from app.services import service_for

        service = service_for("signage")
        entry, errors = service.create_entry({
            "指示内容": "B馆西入口导视", "安装点位": "B馆西侧入口",
            "尺寸规格": "900x450mm", "场馆名称": B馆, "点位名称": "西入口",
            "点位版本": "v2", "登记编号": "SIGN-0100", "负责人": "李布展",
        })
        self.assertEqual(errors, [])
        receipt = exhibition.signage_point_receipt(B馆, "西入口")
        self.assertTrue(receipt["ok"])
        self.assertEqual(receipt["旧点位文本"], "B馆西侧入口")
        self.assertEqual([s["登记编号"] for s in receipt["导视牌"]], ["SIGN-0100"])


class TestInstallValidation(unittest.TestCase):
    def setUp(self):
        reset_store()
        exhibition.migrate_signage_points()

    def test_v2_install_requires_original_no(self):
        from app.services import service_for

        service = service_for("signage_install")
        errors = service.validate_entry({
            "安装单号": "SIGNI-0100", "场馆名称": A馆, "点位名称": "东入口",
            "导视牌编号": "SIGN-0001", "安装版本": "v2",
        })
        self.assertTrue(any("原安装单号" in e for e in errors), errors)

    def test_v2_install_rejects_in_flight_duplicate(self):
        from app.services import service_for

        service = service_for("signage_install")
        errors = service.validate_entry({
            "安装单号": "SIGNI-0101", "场馆名称": A馆, "点位名称": "东入口",
            "导视牌编号": "SIGN-0001", "安装版本": "v2", "原安装单号": "SIGNI-0001",
        })
        self.assertTrue(any("在途安装单" in e for e in errors), errors)

    def test_v2_install_cross_venue_original_rejected(self):
        from app.services import service_for

        service = service_for("signage_install")
        errors = service.validate_entry({
            "安装单号": "SIGNI-0102", "场馆名称": A馆, "点位名称": "东入口",
            "导视牌编号": "SIGN-0001", "安装版本": "v2", "原安装单号": "SIGNI-0002",
        })
        self.assertTrue(any("不匹配" in e for e in errors), errors)


class TestDeployAudit(unittest.TestCase):
    def setUp(self):
        reset_store()
        exhibition.migrate_signage_points()

    def test_audit_after_incident_and_install_continue(self):
        exhibition.create_emergency_redirect(
            2, venue_name=A馆, point_name="东入口", original_install_no="SIGNI-0001")
        exhibition.continue_signage_install(1)

        audit = exhibition.signage_change_audit()
        self.assertTrue(audit["ok"])
        affected = {row["登记编号"] for row in audit["affected_signage"]}
        self.assertEqual(affected, {"SIGN-0001"})
        unaffected = {row["登记编号"] for row in audit["unaffected_same_name_signage"]}
        self.assertIn("SIGN-0003", unaffected)
        self.assertNotIn("SIGN-0003", affected)

        pending = {row["登记编号"] for row in audit["pending_owner_signage"]}
        self.assertEqual(pending, {"SIGN-0003", "SIGN-0004"})

    def test_incident_receipt_lists_pending_owner_install(self):
        exhibition.create_emergency_redirect(
            2, venue_name=A馆, point_name="东入口", original_install_no="SIGNI-0001")
        receipt = exhibition.incident_signage_receipt(2)
        self.assertTrue(receipt["ok"])
        self.assertEqual(receipt["redirect_count"], 1)
        self.assertEqual(receipt["redirects"][0]["导视牌编号"], "SIGN-0001")
        self.assertEqual(receipt["redirects"][0]["原安装单号"], "SIGNI-0001")
        self.assertEqual(receipt["redirects"][0]["当前牌面"]["换向状态"], "临时换向")

    def test_revoke_then_audit_shows_restored(self):
        created = exhibition.create_emergency_redirect(
            2, venue_name=A馆, point_name="东入口", original_install_no="SIGNI-0001")
        exhibition.revoke_redirect(created["redirect"]["id"])
        audit = exhibition.signage_change_audit()
        row = next(r for r in audit["affected_signage"] if r["登记编号"] == "SIGN-0001")
        self.assertEqual(row["换向状态"], "正常")
        self.assertEqual(row["最后动作"], "撤销临时换向")
