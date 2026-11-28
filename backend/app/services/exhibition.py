"""会展布展协作引擎：跨模块面积/功率配额校验、DAG拓扑推进、变更传播回退、
交场门禁、冲突检测和执行历史重建。

所有领域规则集中在这里，每个模块 service 通过本引擎完成跨模块校验和联动。
"""
from __future__ import annotations

import copy
import re
import time
from collections import deque
from typing import Any

from app.store import store


# ---------- 面积配额 ----------

def check_venue_capacity(vendor_id: int) -> dict[str, Any]:
    """校验场馆内所有展位面积之和是否超过场馆可用面积。"""
    venue = store.find("venue", vendor_id)
    if venue is None:
        return {"ok": False, "reason": f"场馆 {vendor_id} 不存在", "quota": {}}

    try:
        venue_area = float(str(venue.get("可用面积", "0")).replace("平米", "").replace("㎡", "").strip())
    except (ValueError, AttributeError):
        return {"ok": False, "reason": "场馆可用面积字段无法解析", "quota": {}}

    all_booths = store.rows("booth")
    booth_areas: list[dict[str, Any]] = []
    total_booth_area = 0.0
    for booth in all_booths:
        booth_venue = str(booth.get("所属区域", ""))
        if booth_venue == str(venue.get("场馆名称", "")):
            try:
                area_text = str(booth.get("面积尺寸", "0")).replace("平米", "").replace("㎡", "").strip()
                area = float(area_text)
            except (ValueError, AttributeError):
                area = 0.0
            total_booth_area += area
            booth_areas.append({
                "booth_no": booth.get("展位编号", ""),
                "area": area,
                "status": booth.get("status", ""),
            })

    ok = total_booth_area <= venue_area
    return {
        "ok": ok,
        "reason": "" if ok else f"展位总面积 {total_booth_area}㎡ 超过场馆可用面积 {venue_area}㎡",
        "quota": {
            "venue_area": venue_area,
            "total_booth_area": total_booth_area,
            "remaining": venue_area - total_booth_area,
            "booths": booth_areas,
        },
    }


# ---------- 功率配额 ----------

def check_electrical_quota(booth_no: str) -> dict[str, Any]:
    """校验展位用电回路额定功率之和是否超过展位分配的设计负荷。"""
    booth = store.find_booth(booth_no)
    if booth is None:
        return {"ok": False, "reason": f"展位 {booth_no} 不存在", "quota": {}}

    designs = store.rows("design")
    design_load = 0.0
    for design in designs:
        d_booth = str(design.get("备注说明", ""))
        if d_booth == booth_no:
            try:
                design_load = float(str(design.get("用电负荷", "0")).replace("kW", "").strip())
            except (ValueError, AttributeError):
                design_load = 0.0
            break

    circuits = store.booth_electrical(booth_no)
    total_power = 0.0
    circuit_details: list[dict[str, Any]] = []
    for circuit in circuits:
        try:
            power = float(str(circuit.get("额定功率", "0")).replace("kW", "").replace("W", "").strip())
        except (ValueError, AttributeError):
            power = 0.0
        total_power += power
        circuit_details.append({
            "circuit_id": circuit.get("回路编号", ""),
            "power": power,
            "status": circuit.get("status", ""),
        })

    ok = True
    reason = ""
    if design_load > 0 and total_power > design_load:
        ok = False
        reason = f"用电回路总功率 {total_power}kW 超过展位 {booth_no} 的设计负荷 {design_load}kW"

    return {
        "ok": ok,
        "reason": reason,
        "quota": {
            "booth_no": booth_no,
            "design_load": design_load,
            "total_circuit_power": total_power,
            "over_draw": total_power - design_load if total_power > design_load else 0,
            "circuits": circuit_details,
        },
    }


# ---------- DAG 拓扑推进 ----------

def detect_cycle(nodes: list[dict[str, Any]]) -> list[str] | None:
    """检测前置节点依赖图中是否存在环，有环返回环上节点名称列表。"""
    name_to_id: dict[str, int] = {}
    for node in nodes:
        name = str(node.get("节点名称", ""))
        if name:
            name_to_id[name] = int(node.get("id", 0))

    graph: dict[str, list[str]] = {}
    for node in nodes:
        name = str(node.get("节点名称", ""))
        if not name:
            continue
        pred_text = str(node.get("前置节点", "")).strip()
        preds = [p.strip() for p in pred_text.split(",") if p.strip()]
        graph[name] = preds

    WHITE, GRAY, BLACK = 0, 1, 2
    color: dict[str, int] = {name: WHITE for name in graph}
    parent: dict[str, str | None] = {name: None for name in graph}

    def dfs(u: str) -> bool:
        color[u] = GRAY
        for v in graph.get(u, []):
            if v not in color:
                color[v] = WHITE
                parent[v] = u
                if dfs(v):
                    return True
            elif color.get(v) == GRAY:
                return True
        color[u] = BLACK
        return False

    for node_name in graph:
        if color.get(node_name) == WHITE:
            if dfs(node_name):
                # Find cycle by traversing back
                return [node_name]
    return None


def build_dag_order(nodes: list[dict[str, Any]]) -> list[str]:
    """返回拓扑排序后的节点名称列表。"""
    name_to_node: dict[str, dict[str, Any]] = {}
    for node in nodes:
        name = str(node.get("节点名称", ""))
        if name:
            name_to_node[name] = node

    pred_counts: dict[str, int] = {}
    successors: dict[str, list[str]] = {}
    for node in nodes:
        name = str(node.get("节点名称", ""))
        if not name:
            continue
        pred_text = str(node.get("前置节点", "")).strip()
        preds = [p.strip() for p in pred_text.split(",") if p.strip()]
        pred_counts[name] = len(preds)
        for pred in preds:
            successors.setdefault(pred, []).append(name)

    queue: deque[str] = deque()
    for name in name_to_node:
        if pred_counts.get(name, 0) == 0:
            queue.append(name)

    result: list[str] = []
    while queue:
        current = queue.popleft()
        result.append(current)
        for succ in successors.get(current, []):
            pred_counts[succ] -= 1
            if pred_counts[succ] == 0:
                queue.append(succ)

    return result


def validate_dag_advance(node_id: int) -> dict[str, Any]:
    """检查进度节点是否可以推进（所有前置节点必须已完成）。"""
    node = store.find("construction", node_id)
    if node is None:
        return {"ok": False, "reason": f"进度节点 {node_id} 不存在"}

    all_nodes = store.rows("construction")
    dag_order = build_dag_order(all_nodes)

    node_name = str(node.get("节点名称", ""))
    pred_text = str(node.get("前置节点", "")).strip()
    preds = [p.strip() for p in pred_text.split(",") if p.strip()]

    # 检测环
    cycle = detect_cycle(all_nodes)
    if cycle:
        return {"ok": False, "reason": f"前置依赖存在环：{cycle}", "cycle": cycle}

    # 检查每个前置节点是否已确认
    unfinished_preds: list[str] = []
    for pred_name in preds:
        pred_node = None
        for n in all_nodes:
            if str(n.get("节点名称", "")) == pred_name:
                pred_node = n
                break
        if pred_node and pred_node.get("status") != "已确认":
            unfinished_preds.append(pred_name)

    if unfinished_preds:
        return {
            "ok": False,
            "reason": f"前置节点未完成：{'、'.join(unfinished_preds)}，不能跳过前置节点",
            "unfinished_predecessors": unfinished_preds,
        }

    return {
        "ok": True,
        "reason": "前置条件已满足",
        "node": node_name,
        "predecessors": preds,
        "dag_order": dag_order,
    }


def topological_advance(node_id: int) -> dict[str, Any]:
    """推进进度节点（含 DAG 前置校验）。"""
    validation = validate_dag_advance(node_id)
    if not validation["ok"]:
        return validation

    node = store.find("construction", node_id)
    before_state = copy.deepcopy(node)
    node["status"] = "已确认"
    node["pending"] = False
    node["完成日期"] = validation.get("timestamp", "")

    store.event_log.record(
        module="construction",
        entry_id=node_id,
        action="拓扑推进",
        before=before_state,
        after=copy.deepcopy(node),
        extra={"node_name": node.get("节点名称", ""), "dag_order": validation.get("dag_order", [])},
    )
    return {"ok": True, "reason": f"节点 {node.get('节点名称', '')} 已推进", "node": node, "validation": validation}


# ---------- 安全巡检门禁 ----------

def check_safety_gate(booth_no: str) -> dict[str, Any]:
    """检查展位安全巡检是否全部通过（所有巡检记录状态为已确认）。"""
    inspections = store.booth_safety(booth_no)
    failed: list[dict[str, Any]] = []
    for insp in inspections:
        if insp.get("status") != "已确认":
            failed.append({
                "id": insp.get("id"),
                "point": insp.get("检查点位", ""),
                "level": insp.get("隐患等级", ""),
                "status": insp.get("status", ""),
            })

    return {
        "ok": len(failed) == 0,
        "reason": "" if len(failed) == 0 else f"展位 {booth_no} 有 {len(failed)} 条巡检未通过",
        "total_inspections": len(inspections),
        "failed_inspections": failed,
    }


# ---------- 验收签收门禁 ----------

def validate_checklist_signoff(checklist_id: int) -> dict[str, Any]:
    """验收签收前检查：安全巡检未通过时对应验收项不可签收。"""
    item = store.find("checklist", checklist_id)
    if item is None:
        return {"ok": False, "reason": f"验收项 {checklist_id} 不存在"}

    booth_no = str(item.get("负责班组", ""))
    safety_result = check_safety_gate(booth_no)
    if not safety_result["ok"]:
        return {
            "ok": False,
            "reason": f"展位 {booth_no} 安全巡检未通过，验收项「{item.get('验收条目', '')}」不可签收",
            "safety_check": safety_result,
        }

    return {"ok": True, "reason": "巡检已通过，可以签收", "item": item, "safety_check": safety_result}


# ---------- 交场门禁 ----------

def validate_handover(handover_id: int) -> dict[str, Any]:
    """交场确认必须消费验收清单的完整结论，未签收的验收项导致交场被拒。"""
    handover = store.find("handover", handover_id)
    if handover is None:
        return {"ok": False, "reason": f"交场单 {handover_id} 不存在"}

    booth_no = str(handover.get("遗留事项", ""))
    checklist_items = store.booth_checklist(booth_no)
    unsigned: list[dict[str, Any]] = []
    for item in checklist_items:
        if item.get("status") != "已确认":
            unsigned.append({
                "id": item.get("id"),
                "item": item.get("验收条目", ""),
                "status": item.get("status", ""),
            })

    if unsigned:
        return {
            "ok": False,
            "reason": f"展位 {booth_no} 有 {len(unsigned)} 条验收项未签收，交场被拒绝",
            "unsigned_items": unsigned,
            "checklist_total": len(checklist_items),
        }

    return {
        "ok": True,
        "reason": "验收清单全部签收，可以交场",
        "handover": handover,
        "checklist_total": len(checklist_items),
    }


def do_handover(handover_id: int) -> dict[str, Any]:
    """执行交场确认（含验收门禁校验）。"""
    validation = validate_handover(handover_id)
    if not validation["ok"]:
        return validation

    handover = store.find("handover", handover_id)
    before_state = copy.deepcopy(handover)
    handover["status"] = "已确认"
    handover["pending"] = False

    booth_no = str(handover.get("遗留事项", ""))
    store.event_log.record(
        module="handover",
        entry_id=handover_id,
        action="完成交场",
        before=before_state,
        after=copy.deepcopy(handover),
        extra={"booth_no": booth_no, "checklist_validated": True,
                "checklist_total": validation.get("checklist_total", 0)},
    )
    return {"ok": True, "reason": "交场完成", "handover": handover, "validation": validation}


# ---------- 变更传播与回退 ----------

def propagate_change_order(change_id: int) -> dict[str, Any]:
    """签发变更指令后，受影响展位的进度节点回到'待确认'并需要重新验收。"""
    change = store.find("change_order", change_id)
    if change is None:
        return {"ok": False, "reason": f"变更单 {change_id} 不存在"}

    booth_no_list = str(change.get("影响展位", "")).split(",")
    booth_no_list = [b.strip() for b in booth_no_list if b.strip()]
    affected_nodes: list[dict[str, Any]] = []
    affected_checklists: list[dict[str, Any]] = []

    for booth_no in booth_no_list:
        # 回退进度节点
        construction_nodes = store.rows("construction")
        for node in construction_nodes:
            node_booth = str(node.get("备注说明", ""))
            if booth_no in node_booth and node.get("status") == "已确认":
                node["status"] = "待确认"
                node["pending"] = True
                node["abnormal"] = True
                affected_nodes.append({"id": node.get("id"), "name": node.get("节点名称", "")})

        # 标记验收项需重新验收
        checklist_items = store.rows("checklist")
        for item in checklist_items:
            if str(item.get("负责班组", "")) == booth_no and item.get("status") == "已确认":
                item["status"] = "待确认"
                item["pending"] = True
                item["abnormal"] = True
                affected_checklists.append({"id": item.get("id"), "item": item.get("验收条目", "")})

    before_state = copy.deepcopy(change)
    change["status"] = "已确认"
    change["pending"] = False

    store.event_log.record(
        module="change_order",
        entry_id=change_id,
        action="签发变更-传播回退",
        before=before_state,
        after=copy.deepcopy(change),
        extra={
            "affected_booths": booth_no_list,
            "reverted_nodes": len(affected_nodes),
            "reverted_checklists": len(affected_checklists),
        },
    )
    store.rebuild_indices()

    return {
        "ok": True,
        "reason": f"变更已签发，{len(affected_nodes)} 个进度节点和 {len(affected_checklists)} 条验收项已回退",
        "affected_booths": booth_no_list,
        "affected_nodes": affected_nodes,
        "affected_checklists": affected_checklists,
    }


# ---------- 展品运输排期冲突检测 ----------

def detect_schedule_conflicts() -> list[dict[str, Any]]:
    """检测展品运输预计到达晚于布展起始时的排期冲突。"""
    transports = store.rows("transport")
    schedules = store.rows("schedule")
    conflicts: list[dict[str, Any]] = []

    for transport in transports:
        if transport.get("status") != "已确认":
            continue
        arrival = str(transport.get("预计到达", ""))
        for schedule in schedules:
            if schedule.get("status") != "已确认":
                continue
            setup_start = str(schedule.get("布展起始", ""))
            if arrival and setup_start and arrival > setup_start:
                conflicts.append({
                    "transport_id": transport.get("id"),
                    "exhibit": transport.get("展品名称", ""),
                    "arrival": arrival,
                    "schedule_id": schedule.get("id"),
                    "event": schedule.get("活动名称", ""),
                    "setup_start": setup_start,
                    "conflict": f"展品 {transport.get('展品名称', '')} 预计到达 {arrival} 晚于布展起始 {setup_start}",
                })

    return conflicts


# ---------- 执行历史重建 ----------

def booth_execution_history(booth_no: str) -> dict[str, Any]:
    """从事件日志中重建展位的完整执行历史。"""
    booth = store.find_booth(booth_no)
    events = store.event_log.for_booth(booth_no)

    # 也可能包含 booth 自身的事件
    for event in store.event_log.for_module("booth"):
        after = event.get("after") or {}
        if after.get("展位编号") == booth_no:
            if event not in events:
                events.append(event)

    events.sort(key=lambda e: e["timestamp"])

    # 汇总当前状态
    design = None
    for d in store.rows("design"):
        if str(d.get("备注说明", "")) == booth_no:
            design = d
            break

    return {
        "booth_no": booth_no,
        "booth": booth,
        "design": design,
        "events": events,
        "event_count": len(events),
        "current_safety": check_safety_gate(booth_no),
        "current_electrical": check_electrical_quota(booth_no),
        "schedule_conflicts": [c for c in detect_schedule_conflicts()
                                if booth_no in str(c)],
    }


# ---------- 幂等请求识别 ----------

def ensure_idempotent(module: str, entry_id: int, action: str) -> dict[str, Any]:
    """检查请求是否已经处理过（基于事件日志），返回已处理结果或 None。"""
    for event in reversed(store.event_log.for_module(module, entry_id)):
        if event["action"] == action:
            after = event.get("after")
            if after:
                return {"idempotent": True, "cached_result": after, "event_id": event["id"]}
    return {"idempotent": False}


# ---------- 配额综合视图 ----------

# ---------- 跨模块关联查询 ----------

def booth_venue_info(booth_no: str) -> dict[str, Any]:
    """查找展位所属的场馆信息（展位→场馆）。"""
    booth = store.find_booth(booth_no)
    if booth is None:
        return {"ok": False, "reason": f"展位 {booth_no} 不存在"}
    venue_name = str(booth.get("所属区域", ""))
    for venue in store.rows("venue"):
        if str(venue.get("场馆名称", "")) == venue_name:
            return {"ok": True, "booth": booth, "venue": venue, "venue_name": venue_name}
    return {"ok": False, "reason": f"展位 {booth_no} 的场馆 {venue_name} 不存在", "booth": booth}


def exhibitor_booth_info(exhibitor_id: int) -> dict[str, Any]:
    """查找参展商关联的展位信息（参展商→展位）。"""
    exhibitor = store.find("exhibitor", exhibitor_id)
    if exhibitor is None:
        return {"ok": False, "reason": f"参展商 {exhibitor_id} 不存在"}
    remark = str(exhibitor.get("备注说明", ""))
    booth = store.find_booth(remark) if remark else None
    return {
        "ok": True,
        "exhibitor": exhibitor,
        "booth": booth,
        "booth_no": remark,
        "linked": booth is not None,
    }


def design_booth_info(design_id: int) -> dict[str, Any]:
    """查找设计方案对应的展位信息（设计→展位）。"""
    design = store.find("design", design_id)
    if design is None:
        return {"ok": False, "reason": f"设计方案 {design_id} 不存在"}
    remark = str(design.get("备注说明", ""))
    booth = store.find_booth(remark) if remark else None
    return {
        "ok": True,
        "design": design,
        "booth": booth,
        "booth_no": remark,
        "linked": booth is not None,
    }


def material_design_info(material_id: int) -> dict[str, Any]:
    """查找物料对应的设计方案信息（物料→设计）。"""
    material = store.find("material", material_id)
    if material is None:
        return {"ok": False, "reason": f"物料 {material_id} 不存在"}
    remark = str(material.get("备注说明", ""))
    designs = store.rows("design")
    matched_design = None
    for design in designs:
        if str(design.get("备注说明", "")) == remark:
            matched_design = design
            break
    booth = store.find_booth(remark) if remark else None
    return {
        "ok": True,
        "material": material,
        "design": matched_design,
        "booth": booth,
        "booth_no": remark,
        "linked": matched_design is not None,
    }


def incident_venue_info(incident_id: int) -> dict[str, Any]:
    """查找突发事件对应的场馆信息（事件→场馆）。"""
    incident = store.find("incident", incident_id)
    if incident is None:
        return {"ok": False, "reason": f"事件记录 {incident_id} 不存在"}
    location = str(incident.get("发生位置", ""))
    matched_venue = None
    for venue in store.rows("venue"):
        if str(venue.get("场馆名称", "")) in location or location in str(venue.get("场馆名称", "")):
            matched_venue = venue
            break
    booth_no = location.split("顶部")[0] if "顶部" in location else location
    booth = store.find_booth(booth_no) if booth_no else None
    if booth and not matched_venue:
        venue_name = str(booth.get("所属区域", ""))
        for venue in store.rows("venue"):
            if str(venue.get("场馆名称", "")) == venue_name:
                matched_venue = venue
                break
    return {
        "ok": True,
        "incident": incident,
        "venue": matched_venue,
        "booth": booth,
        "linked": matched_venue is not None or booth is not None,
    }


def handover_schedule_info(handover_id: int) -> dict[str, Any]:
    """查找交场确认对应的排期信息（交场→排期）。"""
    handover = store.find("handover", handover_id)
    if handover is None:
        return {"ok": False, "reason": f"交场单 {handover_id} 不存在"}
    schedules = store.rows("schedule")
    active_schedule = None
    for schedule in schedules:
        if schedule.get("status") == "已确认":
            active_schedule = schedule
            break
    booth_no = str(handover.get("遗留事项", ""))
    booth = store.find_booth(booth_no) if booth_no else None
    return {
        "ok": True,
        "handover": handover,
        "schedule": active_schedule,
        "booth": booth,
        "linked": active_schedule is not None,
    }


def cross_module_snapshot(booth_no: str) -> dict[str, Any]:
    """跨模块全局快照：查询展位的全链路关联数据。"""
    booth = store.find_booth(booth_no)
    if booth is None:
        return {"ok": False, "reason": f"展位 {booth_no} 不存在"}

    venue_name = str(booth.get("所属区域", ""))
    venue = None
    for v in store.rows("venue"):
        if str(v.get("场馆名称", "")) == venue_name:
            venue = v
            break

    exhibitors = [e for e in store.rows("exhibitor")
                  if str(e.get("备注说明", "")) == booth_no]
    designs = [d for d in store.rows("design")
               if str(d.get("备注说明", "")) == booth_no]
    materials = [m for m in store.rows("material")
                 if str(m.get("备注说明", "")) == booth_no]
    electricals = store.booth_electrical(booth_no)
    safeties = store.booth_safety(booth_no)
    lightings = [l for l in store.rows("lighting")
                 if booth_no in str(l.get("备注说明", ""))]
    audio_visuals = [av for av in store.rows("audio_visual")
                     if booth_no in str(av.get("备注说明", ""))]
    furnitures = [f for f in store.rows("furniture")
                  if booth_no in str(f.get("备注说明", ""))]
    constructions = [c for c in store.rows("construction")
                     if booth_no in str(c.get("备注说明", ""))]
    checklists = store.booth_checklist(booth_no)
    change_orders = [co for co in store.rows("change_order")
                     if booth_no in str(co.get("影响展位", ""))]
    handovers = store.booth_handover(booth_no)
    incidents = [inc for inc in store.rows("incident")
                 if booth_no in str(inc.get("发生位置", ""))]

    return {
        "ok": True,
        "booth_no": booth_no,
        "booth": booth,
        "venue": venue,
        "exhibitors": exhibitors,
        "designs": designs,
        "materials": materials,
        "electricals": electricals,
        "safeties": safeties,
        "lightings": lightings,
        "audio_visuals": audio_visuals,
        "furnitures": furnitures,
        "constructions": constructions,
        "checklists": checklists,
        "change_orders": change_orders,
        "handovers": handovers,
        "incidents": incidents,
        "module_count": sum(1 for v in [
            booth, venue, exhibitors, designs, materials, electricals,
            safeties, lightings, audio_visuals, furnitures, constructions,
            checklists, change_orders, handovers, incidents
        ] if v),
    }


def quota_summary() -> dict[str, Any]:
    """全场面积配额与功率配额的综合结论。"""
    venues = store.rows("venue")
    booths = store.rows("booth")
    quota_results: list[dict[str, Any]] = []

    for venue in venues:
        if venue.get("status") != "已确认":
            continue
        v_result = check_venue_capacity(int(venue.get("id", 0)))
        quota_results.append({
            "venue": venue.get("场馆名称", ""),
            "venue_id": venue.get("id"),
            **v_result,
        })

    booth_power_results: list[dict[str, Any]] = []
    for booth in booths:
        if booth.get("status") != "已确认":
            continue
        booth_no = str(booth.get("展位编号", ""))
        if booth_no:
            p_result = check_electrical_quota(booth_no)
            if p_result.get("quota"):
                booth_power_results.append(p_result)

    schedule_conflicts = detect_schedule_conflicts()
    dag_cycle = detect_cycle(store.rows("construction"))

    return {
        "area_quotas": quota_results,
        "power_quotas": booth_power_results,
        "schedule_conflicts": schedule_conflicts,
        "schedule_conflict_count": len(schedule_conflicts),
        "dag_cycle": dag_cycle,
        "dag_ok": dag_cycle is None,
        "overall_ok": all(q.get("ok", True) for q in quota_results)
                       and all(p.get("ok", True) for p in booth_power_results)
                       and len(schedule_conflicts) == 0
                       and dag_cycle is None,
    }

# ---------- 导视点位迁移与应急换向 ----------
#
# 迁移目标：把 v1.0 的自由文本安装点位收敛到 v2 的「场馆名称 + 点位名称」，
# 同时保留旧点位文本，保证场馆点位回执和旧安装回执都能追溯到登记编号。
# 关键约束：
#   1. 点位归属必须按场馆判定，两个场馆可以各自登记同名入口。
#   2. 归属未核对的旧牌不能被事故单/应急换向误改。
#   3. v2 部署后的应急换向必须关联原安装单号才能办理。
#   4. 同名点位的在途安装与应急换向冲突时，只按原安装单号精确落到一块牌。

SIGNAGE_POINT_VERSION = "v2"

# 字段别名：旧表单/外部调用可能用不同叫法，统一收敛到 v2 字段。
VENUE_FIELD_ALIASES = ("场馆名称", "所属场馆", "场馆")
POINT_FIELD_ALIASES = ("点位名称", "入口名称", "点位")
INSTALL_NO_ALIASES = ("原安装单号", "原单号", "安装单号")


def _pick(values: dict[str, Any], names: tuple[str, ...]) -> str:
    for name in names:
        value = values.get(name)
        if value is not None and str(value).strip():
            return str(value).strip()
    return ""

# 旧文本中没有明确场馆前缀时，只能用唯一命中来推断归属；多个场馆同名一律视为无法确定。
_LEGACY_POINT_ALIASES = {
    "A馆入口左侧": ("A馆主展厅", "东入口"),
    "A馆东侧入口": ("A馆主展厅", "东入口"),
    "A馆入口": ("A馆主展厅", "东入口"),
    "B馆东侧入口": ("B馆多功能厅", "东入口"),
    "B馆入口": ("B馆多功能厅", "东入口"),
    "A馆通道交叉口": ("A馆主展厅", "通道交叉口"),
    "B馆货梯旁": ("B馆多功能厅", "货梯口"),
}


def _normalize_point_name(text: str) -> str:
    """把 v1.0 的自由文本点位归一到 v2 点位名（东入口/通道交叉口等）。"""
    raw = str(text or "").strip()
    if not raw:
        return ""
    if raw in _LEGACY_POINT_ALIASES:
        return _LEGACY_POINT_ALIASES[raw][1]
    if raw.endswith("入口") or "入口" in raw:
        return "东入口" if "东" in raw else raw
    if "交叉口" in raw:
        return "通道交叉口"
    if "货梯" in raw:
        return "货梯口"
    return raw


def _infer_venue_from_text(text: str) -> str:
    """从旧文本中识别场馆前缀；识别不到返回空串，交给唯一命中规则。"""
    raw = str(text or "").strip()
    if not raw:
        return ""
    if raw in _LEGACY_POINT_ALIASES:
        return _LEGACY_POINT_ALIASES[raw][0]
    candidates = {str(v.get("场馆名称", "")) for v in store.rows("venue")}
    matched = [
        name for name in candidates
        if name and (name in raw or name.replace("主展厅", "").replace("多功能厅", "") in raw)
    ]
    return matched[0] if len(matched) == 1 else ""


def _point_rows() -> list[dict[str, Any]]:
    return store.rows("signage_point")


def find_point(venue_name: str, point_name: str) -> dict[str, Any] | None:
    """按「场馆 + 点位名」精确定位 v2 点位，同名入口在不同场馆互不影响。"""
    for row in _point_rows():
        if str(row.get("场馆名称", "")) == venue_name and str(row.get("点位名称", "")) == point_name:
            return row
    return None


def resolve_point(venue_name: str = "", point_name: str = "", legacy_text: str = "") -> dict[str, Any]:
    """把调用方给的点位信息解析成唯一归属，无法唯一确定时明确返回原因。

    返回 `{"ok", "venue", "point", "reason", "ambiguous"}`。
    """
    venue = str(venue_name or "").strip()
    point = str(point_name or "").strip()
    legacy = str(legacy_text or "").strip()

    if not venue and legacy:
        venue = _infer_venue_from_text(legacy)
    if not point and legacy:
        point = _normalize_point_name(legacy)

    if not venue:
        # 只给了点位名时，要求全场唯一命中；两个场馆都有东入口时不能猜。
        candidates = [r for r in _point_rows() if str(r.get("点位名称", "")) == point]
        if len(candidates) == 1:
            return {"ok": True, "venue": str(candidates[0].get("场馆名称", "")),
                    "point": point, "row": candidates[0], "reason": "", "ambiguous": False}
        if len(candidates) > 1:
            venues = [str(r.get("场馆名称", "")) for r in candidates]
            return {"ok": False, "venue": "", "point": point,
                    "reason": f"点位「{point}」在多个场馆均有登记（{'、'.join(venues)}），必须指明场馆",
                    "ambiguous": True, "candidates": candidates}
        return {"ok": False, "venue": "", "point": point,
                "reason": f"点位「{point}」没有登记记录，无法确定归属",
                "ambiguous": False, "candidates": []}

    row = find_point(venue, point)
    if row is None:
        # 调用方可能仍传 v1 的自由文本（如「A馆入口左侧」），归一后再查一次。
        normalized = _normalize_point_name(point) or _normalize_point_name(legacy)
        if normalized and normalized != point:
            row = find_point(venue, normalized)
            if row is not None:
                point = normalized
    if row is None:
        return {"ok": False, "venue": venue, "point": point,
                "reason": f"{venue} 没有登记点位「{point}」", "ambiguous": False, "candidates": []}
    return {"ok": True, "venue": venue, "point": point, "row": row,
            "reason": "", "ambiguous": False}


def signage_point_receipt(venue_name: str = "", point_name: str = "") -> dict[str, Any]:
    """场馆点位回执：明确点位归属、登记编号和旧点位文本。"""
    resolved = resolve_point(venue_name, point_name)
    if not resolved["ok"]:
        return {"ok": False, "reason": resolved["reason"], **resolved}

    row = resolved["row"]
    signs = [
        s for s in store.rows("signage")
        if str(s.get("场馆名称", "")) == resolved["venue"]
        and str(s.get("点位名称", "")) == resolved["point"]
        and s.get("status") != "已撤回"
    ]
    installs = [
        i for i in store.rows("signage_install")
        if str(i.get("场馆名称", "")) == resolved["venue"]
        and str(i.get("点位名称", "")) == resolved["point"]
    ]
    return {
        "ok": True,
        "归属场馆": resolved["venue"],
        "点位名称": resolved["point"],
        "点位版本": row.get("点位版本", ""),
        "点位登记编号": row.get("登记编号", ""),
        "归属状态": row.get("归属状态", ""),
        "旧点位文本": row.get("旧点位文本", ""),
        "导视牌": [
            {
                "id": s.get("id"),
                "登记编号": s.get("登记编号", ""),
                "指示内容": s.get("指示内容", ""),
                "安装点位": s.get("安装点位", ""),
                "旧点位文本": s.get("旧点位文本", s.get("安装点位", "")),
                "指示方向": s.get("指示方向", ""),
                "换向状态": s.get("换向状态", ""),
                "归属状态": s.get("归属状态", ""),
                "status": s.get("status", ""),
            }
            for s in signs
        ],
        "安装单": [
            {
                "id": i.get("id"),
                "安装单号": i.get("安装单号", ""),
                "安装版本": i.get("安装版本", ""),
                "原安装单号": i.get("原安装单号", ""),
                "安装状态": i.get("安装状态", ""),
                "归属核对": i.get("归属核对", ""),
                "临时换向": i.get("临时换向", ""),
                "status": i.get("status", ""),
            }
            for i in installs
        ],
    }


def signage_legacy_receipt(reg_no: str) -> dict[str, Any]:
    """按登记编号反查旧安装回执，保留旧点位文本与登记编号。"""
    key = str(reg_no or "").strip()
    if not key:
        return {"ok": False, "reason": "登记编号不能为空"}

    sign = next(
        (s for s in store.rows("signage")
         if key in (str(s.get("登记编号", "")), str(s.get("id", "")))), None)
    install = next(
        (i for i in store.rows("signage_install")
         if key in (str(i.get("登记编号", "")), str(i.get("安装单号", "")), str(i.get("id", "")))), None)
    point = next((p for p in _point_rows() if str(p.get("登记编号", "")) == key), None)

    if sign is None and install is None and point is None:
        return {"ok": False, "reason": f"登记编号 {key} 没有对应的导视/安装/点位记录"}

    return {
        "ok": True,
        "登记编号": key,
        "导视牌": sign,
        "安装单": install,
        "点位": point,
        # 交接示例数据要求即使老记录没有 v2 字段也能读出旧点位文本
        "旧点位文本": (sign or {}).get("旧点位文本") or (sign or {}).get("安装点位")
                      or (install or {}).get("旧点位文本") or (install or {}).get("点位名称")
                      or (point or {}).get("旧点位文本", ""),
    }


def migrate_signage_points(dry_run: bool = False) -> dict[str, Any]:
    """把 v1.0 导视记录迁移到 v2 点位模型，逐条保留旧点位文本。

    迁移只补齐字段，不改动作状态，也不把归属未核对的旧牌自动算作已核对：
    无法唯一确定场馆的旧牌进入「待归属」，必须人工补场馆后才能参与应急换向。
    """
    migrated: list[dict[str, Any]] = []
    pending_owner: list[dict[str, Any]] = []
    already_v2: list[dict[str, Any]] = []

    for sign in store.rows("signage"):
        if str(sign.get("点位版本", "")) == SIGNAGE_POINT_VERSION:
            already_v2.append({"id": sign.get("id"), "登记编号": sign.get("登记编号", "")})
            continue

        legacy_text = str(sign.get("旧点位文本") or sign.get("安装点位", "")).strip()
        venue = str(sign.get("场馆名称", "")).strip() or _infer_venue_from_text(legacy_text)
        point = str(sign.get("点位名称", "")).strip() or _normalize_point_name(legacy_text)

        resolved = resolve_point(venue, point, legacy_text)
        if resolved["ok"]:
            venue = resolved["venue"]
            point = resolved["point"]
            if not dry_run:
                if not resolved["row"].get("旧点位文本"):
                    resolved["row"]["旧点位文本"] = legacy_text
                if not resolved["row"].get("场馆名称"):
                    resolved["row"]["场馆名称"] = venue
                resolved["row"]["点位版本"] = SIGNAGE_POINT_VERSION
        else:
            pending_owner.append({
                "id": sign.get("id"),
                "登记编号": sign.get("登记编号", ""),
                "旧点位文本": legacy_text,
                "reason": resolved["reason"],
            })

        if not dry_run:
            sign["旧点位文本"] = legacy_text
            if venue:
                sign["场馆名称"] = venue
            if point:
                sign["点位名称"] = point
            # 只有能唯一落到场馆点位时才升级为 v2；其余保持 v1.0 待人工核对归属。
            sign["点位版本"] = SIGNAGE_POINT_VERSION if resolved["ok"] else "v1.0"
            if not sign.get("指示方向"):
                sign["指示方向"] = "正向"
            if not sign.get("换向状态"):
                sign["换向状态"] = "正常"
            if resolved["ok"]:
                sign.setdefault("归属状态", "已核对")
            else:
                # 无法落到唯一场馆时，旧的「已核对」不再成立，必须重新核对。
                sign["归属状态"] = "未核对"
            sign["生效版本"] = SIGNAGE_POINT_VERSION if resolved["ok"] else sign.get("生效版本", "v1.0")

        migrated.append({
            "id": sign.get("id"),
            "登记编号": sign.get("登记编号", ""),
            "场馆名称": venue,
            "点位名称": point,
            "旧点位文本": legacy_text,
            "点位版本": sign.get("点位版本", ""),
            "归属状态": sign.get("归属状态", ""),
        })

    if not dry_run:
        store.event_log.record(
            module="signage",
            entry_id=0,
            action="迁移点位到v2",
            extra={"migrated": len(migrated), "pending_owner": len(pending_owner)},
        )
        store.rebuild_indices()

    return {
        "ok": len(pending_owner) == 0,
        "dry_run": dry_run,
        "target_version": SIGNAGE_POINT_VERSION,
        "migrated": migrated,
        "migrated_count": len(migrated),
        "already_v2": already_v2,
        "pending_owner": pending_owner,
        "pending_owner_count": len(pending_owner),
        "reason": "" if not pending_owner else f"{len(pending_owner)} 条旧牌无法确定归属，需人工补场馆",
    }


def confirm_point_ownership(signage_id: int, venue_name: str, point_name: str = "") -> dict[str, Any]:
    """人工补齐旧牌归属：确认后旧牌才允许被事故单/应急换向引用。"""
    sign = store.find("signage", signage_id)
    if sign is None:
        return {"ok": False, "reason": f"导视牌 {signage_id} 不存在"}

    legacy_text = str(sign.get("旧点位文本") or sign.get("安装点位", ""))
    point = str(point_name or "").strip() or _normalize_point_name(legacy_text)
    resolved = resolve_point(venue_name, point, legacy_text)
    if not resolved["ok"]:
        return {"ok": False, "reason": resolved["reason"], **resolved}

    before = copy.deepcopy(sign)
    sign["场馆名称"] = resolved["venue"]
    sign["点位名称"] = resolved["point"]
    sign["旧点位文本"] = legacy_text
    sign["点位版本"] = SIGNAGE_POINT_VERSION
    sign["归属状态"] = "已核对"
    sign["生效版本"] = SIGNAGE_POINT_VERSION
    if not sign.get("指示方向"):
        sign["指示方向"] = "正向"
    if not sign.get("换向状态"):
        sign["换向状态"] = "正常"

    point_row = resolved["row"]
    point_row["归属状态"] = "已核对"
    point_row["点位版本"] = SIGNAGE_POINT_VERSION
    if not point_row.get("旧点位文本"):
        point_row["旧点位文本"] = legacy_text
    if not point_row.get("关联导视牌"):
        point_row["关联导视牌"] = sign.get("登记编号", "")

    store.event_log.record(
        module="signage", entry_id=signage_id, action="核对归属",
        before=before, after=copy.deepcopy(sign),
        extra={"venue": sign["场馆名称"], "point": sign["点位名称"], "legacy_text": legacy_text},
    )
    store.rebuild_indices()
    return {"ok": True, "reason": "归属已核对", "signage": sign, "point": point_row}


def _install_conflicts_for_sign(sign: dict[str, Any]) -> list[dict[str, Any]]:
    """找出同一点位上仍在途（未完成/未撤回）的安装单。"""
    venue = str(sign.get("场馆名称", ""))
    point = str(sign.get("点位名称", ""))
    reg_no = str(sign.get("登记编号", ""))
    conflicts = []
    for install in store.rows("signage_install"):
        if install.get("status") in ("已撤回", "已确认"):
            continue
        same_point = (
            str(install.get("场馆名称", "")) == venue
            and str(install.get("点位名称", "")) == point
        )
        same_sign = str(install.get("导视牌编号", "")) == reg_no
        if same_point or same_sign:
            conflicts.append(install)
    return conflicts


def create_emergency_redirect(
    incident_id: int | str,
    signage_id: int | None = None,
    venue_name: str = "",
    point_name: str = "",
    original_install_no: str = "",
    direction: str = "反向",
    temporary: bool = True,
    signage_reg_no: str = "",
) -> dict[str, Any]:
    """事故单发起应急换向：必须精确定位到一块牌，并关联原安装单号。

    同名入口场景下，仅给点位名不足以定位；必须带场馆或导视牌 id。
    若原安装单号缺失、或该牌归属未核对、或同点位有在途安装，
    都拒绝换向并返回需要补办的事项，避免误改另一馆的牌。
    """
    incident = store.find("incident", incident_id) if isinstance(incident_id, int) or str(incident_id).isdigit() else None
    if incident is None:
        # 也接受事故登记编号（INCI-0002）。
        incident = next(
            (row for row in store.rows("incident")
             if str(row.get("登记编号", "")) == str(incident_id)),
            None)
    if incident is None:
        return {"ok": False, "reason": f"突发事件 {incident_id} 不存在"}

    original_no = str(original_install_no or "").strip()

    # 1. 先按导视牌 id / 登记编号 / 场馆+点位定位唯一一块牌
    sign: dict[str, Any] | None = None
    if signage_id is not None:
        sign = store.find("signage", signage_id)
        if sign is None:
            return {"ok": False, "reason": f"导视牌 {signage_id} 不存在"}
    elif str(signage_reg_no or "").strip():
        sign = next(
            (s for s in store.rows("signage")
             if str(s.get("登记编号", "")) == str(signage_reg_no).strip()),
            None)
        if sign is None:
            return {"ok": False, "reason": f"导视牌 {signage_reg_no} 不存在"}
    else:
        resolved = resolve_point(venue_name, point_name)
        if not resolved["ok"]:
            # 事故单场景下要给出更具体的同名冲突说明
            if resolved.get("ambiguous"):
                candidates = [
                    {"id": c.get("id"), "登记编号": c.get("关联导视牌", ""),
                     "场馆名称": c.get("场馆名称", ""), "点位名称": c.get("点位名称", ""),
                     "归属状态": c.get("归属状态", "")}
                    for c in resolved.get("candidates", [])
                ]
                return {
                    "ok": False,
                    "reason": f"{resolved['reason']}；请补充场馆名称或导视牌 id 后再办理换向",
                    "ambiguous": True,
                    "candidates": candidates,
                    "requires": ["场馆名称或导视牌id"],
                }
            return {"ok": False, "reason": resolved["reason"], **resolved}
        venue = resolved["venue"]
        point = resolved["point"]
        matches = [
            s for s in store.rows("signage")
            if str(s.get("场馆名称", "")) == venue
            and str(s.get("点位名称", "")) == point
            and s.get("status") != "已撤回"
            and str(s.get("安全保障豁免", "")) != "是"
        ]
        if not matches:
            return {"ok": False, "reason": f"{venue} 点位「{point}」没有可换向的导视牌"}
        if len(matches) > 1:
            return {
                "ok": False,
                "reason": f"{venue} 点位「{point}」有多块导视牌，请指定导视牌 id",
                "candidates": [
                    {"id": m.get("id"), "登记编号": m.get("登记编号", ""),
                     "指示内容": m.get("指示内容", "")}
                    for m in matches
                ],
                "requires": ["导视牌id"],
            }
        sign = matches[0]

    # 2. 归属未核对的旧牌不允许被事故单改动（v1 记录只要归属已核对仍可换向）
    if str(sign.get("归属状态", "")) != "已核对":
        return {
            "ok": False,
            "reason": f"导视牌 {sign.get('登记编号', '')} 归属未核对，事故单不能直接换向，请先补归属",
            "requires": ["核对归属"],
            "signage": {"id": sign.get("id"), "登记编号": sign.get("登记编号", ""),
                        "旧点位文本": sign.get("旧点位文本", ""), "归属状态": sign.get("归属状态", "")},
        }

    # 3. v2 部署后的应急换向必须关联原安装单号
    if not original_no:
        return {
            "ok": False,
            "reason": "v2 应急换向必须关联原安装单号",
            "requires": ["原安装单号"],
        }
    original = next(
        (i for i in store.rows("signage_install")
         if original_no in (str(i.get("安装单号", "")), str(i.get("登记编号", "")))),
        None)
    if original is None:
        return {"ok": False, "reason": f"原安装单号 {original_no} 不存在", "requires": ["有效原安装单号"]}
    if str(original.get("导视牌编号", "")) != str(sign.get("登记编号", "")) or \
            str(original.get("场馆名称", "")) != str(sign.get("场馆名称", "")) or \
            str(original.get("点位名称", "")) != str(sign.get("点位名称", "")):
        return {
            "ok": False,
            "reason": f"原安装单 {original_no} 不属于 {sign.get('场馆名称', '')}「{sign.get('点位名称', '')}」的这块牌，不能跨牌换向",
            "requires": ["匹配的原安装单号"],
        }

    # 4. 同名点位在途安装冲突：只允许按原安装单精确续办，不允许顶替
    conflicts = _install_conflicts_for_sign(sign)
    other_conflicts = [c for c in conflicts if str(c.get("安装单号", "")) != original_no]
    if other_conflicts:
        return {
            "ok": False,
            "reason": "同点位存在在途安装单，需先办结或撤销对应安装后再换向",
            "conflicts": [
                {"id": c.get("id"), "安装单号": c.get("安装单号", ""),
                 "安装状态": c.get("安装状态", ""), "归属核对": c.get("归属核对", "")}
                for c in other_conflicts
            ],
            "requires": ["办结在途安装单"],
        }

    # 引用的原安装单本身还在提交中，构成「在途安装 vs 应急换向」冲突：
    # 允许先落临时换向占用牌面，但必须把冲突写在回执里，等旧单确认后续办。
    pending_original = str(original.get("安装状态", "")) in ("提交中", "待确认", "草稿")
    conflict_receipt = None
    if pending_original:
        conflict_receipt = {
            "type": "在途安装与应急换向冲突",
            "point": f"{sign.get('场馆名称', '')}「{sign.get('点位名称', '')}」",
            "install_no": original_no,
            "install_status": original.get("安装状态", ""),
            "resolution": "临时换向先占用本牌；原安装单确认后再从安装单续办 v2 安装",
        }

    # 同一事故单对同一块牌、同一原安装单重复提交，返回已有换向单，避免重复占用。
    existing = next(
        (r for r in store.rows("signage_redirect")
         if str(r.get("事故单号", "")) == str(incident.get("登记编号", ""))
         and str(r.get("导视牌编号", "")) == str(sign.get("登记编号", ""))
         and str(r.get("原安装单号", "")) == original_no
         and str(r.get("撤销状态", "")) != "已撤销"),
        None)
    if existing is not None:
        return {
            "ok": True,
            "reason": "应急换向此前已登记",
            "redirect": existing,
            "signage": sign,
            "conflict": existing.get("冲突说明"),
            "idempotent": True,
            "affected_signage": {"id": sign.get("id"), "登记编号": sign.get("登记编号", ""),
                                 "场馆名称": sign.get("场馆名称", ""), "点位名称": sign.get("点位名称", ""),
                                 "旧点位文本": sign.get("旧点位文本", "")},
            "original_install": {"id": original.get("id"), "安装单号": original.get("安装单号", ""),
                                 "安装状态": original.get("安装状态", "")},
        }

    # 5. 落换向单：绑定导视牌、原安装单号、事故单
    redirect_id = store.next_id("signage_redirect")
    redirect = {
        "id": redirect_id,
        "status": "已确认",
        "pending": False,
        "abnormal": False,
        "场馆名称": sign.get("场馆名称", ""),
        "点位名称": sign.get("点位名称", ""),
        "导视牌编号": sign.get("登记编号", ""),
        "原安装单号": original_no,
        "事故单号": incident.get("登记编号", ""),
        "指示方向": direction,
        "临时换向": "是" if temporary else "否",
        "撤销状态": "",
        "冲突说明": conflict_receipt,
        "登记编号": f"SIGR-{redirect_id:04d}",
        "负责人": incident.get("负责人", ""),
        "生效版本": SIGNAGE_POINT_VERSION,
        "备注说明": f"由事故单 {incident.get('登记编号', '')} 发起，原安装单 {original_no}",
    }
    store.rows("signage_redirect").append(redirect)

    before_sign = copy.deepcopy(sign)
    sign["换向状态"] = "临时换向" if temporary else "已换向"
    sign["指示方向"] = direction
    sign["原安装单号"] = original_no

    store.event_log.record(
        module="signage", entry_id=int(sign.get("id", 0)), action="应急换向",
        before=before_sign, after=copy.deepcopy(sign),
        extra={"incident": incident.get("登记编号", ""), "original_install_no": original_no,
               "venue": sign.get("场馆名称", ""), "point": sign.get("点位名称", ""),
               "temporary": temporary, "redirect_id": redirect_id},
    )
    store.rebuild_indices()
    return {
        "ok": True,
        "reason": "应急换向已登记",
        "redirect": redirect,
        "signage": sign,
        "conflict": conflict_receipt,
        "affected_signage": {"id": sign.get("id"), "登记编号": sign.get("登记编号", ""),
                             "场馆名称": sign.get("场馆名称", ""), "点位名称": sign.get("点位名称", ""),
                             "旧点位文本": sign.get("旧点位文本", "")},
        "original_install": {"id": original.get("id"), "安装单号": original.get("安装单号", ""),
                            "安装状态": original.get("安装状态", "")},
    }


def revoke_redirect(redirect_id: int) -> dict[str, Any]:
    """撤销临时换向：只恢复换向单绑定的那块牌，不碰另一馆同名点位。"""
    redirect = store.find("signage_redirect", redirect_id)
    if redirect is None:
        return {"ok": False, "reason": f"换向单 {redirect_id} 不存在"}
    if str(redirect.get("撤销状态", "")) == "已撤销":
        return {"ok": False, "reason": "换向单已撤销，不能重复撤销"}
    if str(redirect.get("临时换向", "")) != "是":
        return {"ok": False, "reason": "只有临时换向可以撤销，正式换向需走变更指令"}

    venue = str(redirect.get("场馆名称", ""))
    point = str(redirect.get("点位名称", ""))
    reg_no = str(redirect.get("导视牌编号", ""))
    original_no = str(redirect.get("原安装单号", ""))

    sign = next(
        (s for s in store.rows("signage")
         if str(s.get("登记编号", "")) == reg_no
         and str(s.get("场馆名称", "")) == venue
         and str(s.get("点位名称", "")) == point),
        None)
    if sign is None:
        return {"ok": False, "reason": f"换向单绑定的导视牌 {reg_no} 不存在"}
    if str(sign.get("原安装单号", "")) != original_no:
        return {"ok": False, "reason": "导视牌当前换向与原安装单号不一致，拒绝撤销以免误改"}

    before = copy.deepcopy(sign)
    sign["换向状态"] = "正常"
    sign["指示方向"] = "正向"
    sign["原安装单号"] = ""
    redirect["撤销状态"] = "已撤销"
    redirect["status"] = "已撤回"
    redirect["pending"] = False

    store.event_log.record(
        module="signage", entry_id=int(sign.get("id", 0)), action="撤销临时换向",
        before=before, after=copy.deepcopy(sign),
        extra={"redirect_id": redirect_id, "venue": venue, "point": point,
               "original_install_no": original_no, "affected_signage": reg_no},
    )
    store.rebuild_indices()

    # 同名点位的另一馆牌必须保持原状，回执里显式给出对照
    others = [
        {"id": s.get("id"), "登记编号": s.get("登记编号", ""),
         "场馆名称": s.get("场馆名称", ""), "换向状态": s.get("换向状态", "")}
        for s in store.rows("signage")
        if str(s.get("点位名称", "")) == point and str(s.get("场馆名称", "")) != venue
    ]
    return {
        "ok": True,
        "reason": "临时换向已撤销",
        "redirect": redirect,
        "signage": sign,
        "unaffected_same_name_points": others,
    }


def continue_signage_install(install_id: int, direction: str = "") -> dict[str, Any]:
    """从旧安装单续办：先确认 v1 旧单，再按原安装单号落一张 v2 安装单。

    续办严格限定在旧单自己的场馆/点位/导视牌上；同名入口的另一馆不会被带走。
    如果该牌当前有临时换向，续办后的安装单会记录换向方向，便于回执核对。
    """
    install = store.find("signage_install", install_id)
    if install is None:
        return {"ok": False, "reason": f"安装单 {install_id} 不存在"}

    venue = str(install.get("场馆名称", ""))
    point = str(install.get("点位名称", ""))
    sign_no = str(install.get("导视牌编号", ""))
    install_no = str(install.get("安装单号", ""))

    sign = next((s for s in store.rows("signage")
                 if str(s.get("登记编号", "")) == sign_no), None)
    if sign is None:
        return {"ok": False, "reason": f"安装单 {install_no} 关联的导视牌 {sign_no} 不存在"}
    if str(sign.get("场馆名称", "")) != venue or str(sign.get("点位名称", "")) != point:
        return {"ok": False, "reason": "安装单与导视牌的场馆/点位不一致，不能续办"}
    if str(sign.get("归属状态", "")) != "已核对":
        return {
            "ok": False,
            "reason": f"导视牌 {sign_no} 归属未核对，旧安装单需先补归属再续办",
            "requires": ["核对归属"],
        }

    before_install = copy.deepcopy(install)
    first_confirm = str(install.get("安装状态", "")) != "已确认"
    if first_confirm:
        install["status"] = "已确认"
        install["pending"] = False
        install["安装状态"] = "已确认"
        store.event_log.record(
            module="signage_install", entry_id=install_id, action="确认安装",
            before=before_install, after=copy.deepcopy(install),
            extra={"venue": venue, "point": point, "install_no": install_no},
        )

    # 复用同一旧单续办时返回已有的 v2 单据，避免重复落单造成同点位在途冲突。
    existing_v2 = next(
        (i for i in store.rows("signage_install")
         if str(i.get("原安装单号", "")) == install_no
         and str(i.get("安装版本", "")) == SIGNAGE_POINT_VERSION
         and i.get("status") != "已撤回"),
        None,
    )
    if existing_v2 is not None:
        store.rebuild_indices()
        return {
            "ok": True,
            "reason": "旧安装单已确认，v2 安装单此前已续办",
            "install": existing_v2,
            "original_install": install,
            "signage": sign,
            "idempotent": True,
        }

    new_id = store.next_id("signage_install")
    new_install = {
        "id": new_id,
        "status": "待确认",
        "pending": True,
        "abnormal": False,
        "安装单号": f"SIGNI-{new_id:04d}",
        "场馆名称": venue,
        "点位名称": point,
        "导视牌编号": sign_no,
        "安装版本": SIGNAGE_POINT_VERSION,
        "原安装单号": install_no,
        "归属核对": "已核对",
        "安装状态": "待确认",
        "临时换向": "是" if str(sign.get("换向状态", "")) == "临时换向" else "否",
        "旧点位文本": str(install.get("旧点位文本") or sign.get("旧点位文本", "")),
        "登记编号": f"SIGNI-{new_id:04d}",
        "负责人": install.get("负责人", ""),
        "生效版本": SIGNAGE_POINT_VERSION,
        "备注说明": f"由旧安装单 {install_no} 续办" + (f"，换向方向 {direction}" if direction else ""),
    }
    store.rows("signage_install").append(new_install)

    store.event_log.record(
        module="signage_install", entry_id=new_id, action="续办v2安装",
        after=dict(new_install),
        extra={"original_install_no": install_no, "venue": venue, "point": point,
               "direction": direction, "signage_no": sign_no},
    )
    store.rebuild_indices()
    return {
        "ok": True,
        "reason": f"旧安装单 {install_no} 已确认，v2 安装单 {new_install['安装单号']} 已续办",
        "install": new_install,
        "original_install": install,
        "signage": sign,
        "idempotent": False,
    }


def signage_deploy_receipt() -> dict[str, Any]:
    """部署 v2 后的交接收口：列出已迁移牌、待补归属旧牌和待关联原安装单。"""
    signs = [s for s in store.rows("signage") if s.get("status") != "已撤回"]
    points = _point_rows()
    return {
        "ok": True,
        "target_version": SIGNAGE_POINT_VERSION,
        "points": [
            {"场馆名称": p.get("场馆名称", ""), "点位名称": p.get("点位名称", ""),
             "点位版本": p.get("点位版本", ""), "归属状态": p.get("归属状态", ""),
             "登记编号": p.get("登记编号", ""), "旧点位文本": p.get("旧点位文本", "")}
            for p in points
        ],
        "signage": [
            {"id": s.get("id"), "登记编号": s.get("登记编号", ""),
             "场馆名称": s.get("场馆名称", ""), "点位名称": s.get("点位名称", ""),
             "安装点位": s.get("安装点位", ""), "旧点位文本": s.get("旧点位文本", ""),
             "点位版本": s.get("点位版本", ""), "归属状态": s.get("归属状态", ""),
             "换向状态": s.get("换向状态", ""), "原安装单号": s.get("原安装单号", "")}
            for s in signs
        ],
        "pending_owner": [
            {"id": s.get("id"), "登记编号": s.get("登记编号", ""),
             "旧点位文本": s.get("旧点位文本", "")}
            for s in signs if str(s.get("归属状态", "")) != "已核对"
        ],
        "installs": [
            {"id": i.get("id"), "安装单号": i.get("安装单号", ""),
             "场馆名称": i.get("场馆名称", ""), "点位名称": i.get("点位名称", ""),
             "安装版本": i.get("安装版本", ""), "原安装单号": i.get("原安装单号", ""),
             "安装状态": i.get("安装状态", ""), "归属核对": i.get("归属核对", "")}
            for i in store.rows("signage_install")
        ],
        "redirects": list(store.rows("signage_redirect")),
    }


def signage_change_audit() -> dict[str, Any]:
    """核对部署后实际改了哪块牌：按事件日志 + 当前牌面状态给出改动清单。

    同名点位必须按「场馆 + 点位 + 登记编号」三元组对照，不能只看点位名。
    """
    changed: dict[str, dict[str, Any]] = {}
    for event in store.event_log.for_module("signage"):
        if event["action"] not in ("应急换向", "撤销临时换向", "核对归属", "安装确认续办"):
            continue
        after = event.get("after") or {}
        reg_no = str(after.get("登记编号", ""))
        if not reg_no:
            continue
        changed[reg_no] = {
            "登记编号": reg_no,
            "场馆名称": after.get("场馆名称", ""),
            "点位名称": after.get("点位名称", ""),
            "旧点位文本": after.get("旧点位文本", ""),
            "换向状态": after.get("换向状态", ""),
            "指示方向": after.get("指示方向", ""),
            "原安装单号": after.get("原安装单号", ""),
            "最后动作": event["action"],
            "event_id": event["id"],
        }

    signs = store.rows("signage")
    pending_owner = [
        {"id": s.get("id"), "登记编号": s.get("登记编号", ""),
         "场馆名称": s.get("场馆名称", ""), "点位名称": s.get("点位名称", ""),
         "旧点位文本": s.get("旧点位文本", "")}
        for s in signs if str(s.get("归属状态", "")) != "已核对"
    ]
    pending_install_owner = [
        {"id": i.get("id"), "安装单号": i.get("安装单号", ""),
         "场馆名称": i.get("场馆名称", ""), "点位名称": i.get("点位名称", ""),
         "安装状态": i.get("安装状态", ""), "旧点位文本": i.get("旧点位文本", "")}
        for i in store.rows("signage_install")
        if str(i.get("归属核对", "")) != "已核对" and i.get("status") != "已撤回"
    ]

    affected = list(changed.values())
    unaffected = []
    for item in affected:
        for s in signs:
            if str(s.get("点位名称", "")) == str(item["点位名称"]) \
                    and str(s.get("场馆名称", "")) != str(item["场馆名称"]):
                untouched = {
                    "登记编号": s.get("登记编号", ""),
                    "场馆名称": s.get("场馆名称", ""),
                    "点位名称": s.get("点位名称", ""),
                    "换向状态": s.get("换向状态", ""),
                    "指示方向": s.get("指示方向", ""),
                }
                if untouched not in unaffected:
                    unaffected.append(untouched)

    return {
        "ok": True,
        "affected_signage": affected,
        "affected_count": len(affected),
        "unaffected_same_name_signage": unaffected,
        "pending_owner_signage": pending_owner,
        "pending_owner_installs": pending_install_owner,
        "pending_owner_count": len(pending_owner) + len(pending_install_owner),
    }


def incident_signage_receipt(incident_id: int) -> dict[str, Any]:
    """事故单续办回执：事故内容、已发起的换向、落到哪块牌、还差哪张旧单补归属。"""
    incident = store.find("incident", incident_id)
    if incident is None:
        return {"ok": False, "reason": f"突发事件 {incident_id} 不存在"}
    incident_no = str(incident.get("登记编号", ""))
    redirects = [r for r in store.rows("signage_redirect")
                 if str(r.get("事故单号", "")) == incident_no]
    redirect_ids = {int(r.get("id", 0)) for r in redirects}
    affected = []
    for r in redirects:
        sign = next((s for s in store.rows("signage")
                     if str(s.get("登记编号", "")) == str(r.get("导视牌编号", ""))
                     and str(s.get("场馆名称", "")) == str(r.get("场馆名称", ""))), None)
        affected.append({
            "redirect_id": r.get("id"),
            "换向单号": r.get("登记编号", ""),
            "场馆名称": r.get("场馆名称", ""),
            "点位名称": r.get("点位名称", ""),
            "导视牌编号": r.get("导视牌编号", ""),
            "原安装单号": r.get("原安装单号", ""),
            "临时换向": r.get("临时换向", ""),
            "撤销状态": r.get("撤销状态", ""),
            "当前牌面": {
                "换向状态": (sign or {}).get("换向状态", ""),
                "指示方向": (sign or {}).get("指示方向", ""),
                "旧点位文本": (sign or {}).get("旧点位文本", ""),
            } if sign else None,
        })

    related_installs = [i for i in store.rows("signage_install")
                        if str(i.get("安装单号", "")) in
                        {str(r.get("原安装单号", "")) for r in redirects}]
    pending = [
        {"安装单号": i.get("安装单号", ""), "安装状态": i.get("安装状态", ""),
         "归属核对": i.get("归属核对", ""), "旧点位文本": i.get("旧点位文本", "")}
        for i in related_installs if str(i.get("归属核对", "")) != "已核对"
    ]
    return {
        "ok": True,
        "incident": {
            "id": incident.get("id"),
            "登记编号": incident_no,
            "事件类型": incident.get("事件类型", ""),
            "发生位置": incident.get("发生位置", ""),
            "处置班组": incident.get("处置班组", ""),
        },
        "redirects": affected,
        "redirect_count": len(redirects),
        "related_installs": [
            {"id": i.get("id"), "安装单号": i.get("安装单号", ""),
             "场馆名称": i.get("场馆名称", ""), "点位名称": i.get("点位名称", ""),
             "安装版本": i.get("安装版本", ""), "原安装单号": i.get("原安装单号", ""),
             "安装状态": i.get("安装状态", ""), "归属核对": i.get("归属核对", "")}
            for i in related_installs
        ],
        "pending_owner_installs": pending,
        "requires": ([] if redirects else ["发起应急换向"]),
        "event_ids": [e["id"] for e in store.event_log.for_module("signage")
                      if int((e.get("extra") or {}).get("redirect_id", 0)) in redirect_ids],
    }
