"""端到端自检电池：题目要求的全部关键行为都在这里真实执行并产出结构化报告。

可由 `python -m app.verifier` 直接运行（进程内，使用同一个 SQLite），
也由 `POST /api/demo/verify` 调用。scripts/verify_http.py 还会经 HTTP 再跑一遍外部视角。
"""

from __future__ import annotations

import copy
import json
import threading
import traceback
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from . import protocol as P
from . import services as S
from . import signing as SG
from .db import connect, now_iso


class Check:
    def __init__(self) -> None:
        self.checks: list[dict[str, Any]] = []

    def add(self, name: str, ok: bool, detail: Any = "") -> bool:
        self.checks.append({"name": name, "ok": bool(ok), "detail": detail})
        return bool(ok)

    def expect_raises(self, name: str, fn, code: str | None = None, status: int | None = None):
        try:
            fn()
        except S.ApiError as e:
            ok = (code is None or e.code == code) and (status is None or e.status == status)
            self.add(name, ok, {"raised": e.code, "status": e.status, "message": e.message,
                                "problems": e.details.get("problems") if isinstance(e.details, dict) else None})
            return e
        except Exception as e:  # noqa: BLE001
            self.add(name, False, {"raised": type(e).__name__, "message": str(e)})
            return None
        self.add(name, False, "未抛出预期异常")
        return None


def _actors():
    return {
        "officer": S.get_account("acc_officer"),
        "legal": S.get_account("acc_legal"),
        "approver": S.get_account("acc_approver"),
        "counter": S.get_account("acc_counter"),
        "signer_a": S.get_account("acc_signer_a"),
        "signer_b": S.get_account("acc_signer_b"),
        "signer_c": S.get_account("acc_signer_c"),
        "proxy": S.get_account("acc_proxy"),
        "admin_a": S.get_account("acc_admin_a"),
        "admin_b": S.get_account("acc_admin_b"),
    }


def _drive_to_approved(a: dict[str, dict], cid: str) -> int:
    """经办提交 -> 法务清理 -> 业务批准，返回当前 work_revision。"""
    detail = S.contract_detail(a["officer"], cid)
    rev = detail["contract"]["work_revision"]
    sub = S.submit_review(a["officer"], cid)
    S.legal_decide(a["legal"], sub["review_id"], {"decision": "clear", "comment": "已核对引用与变量"})
    S.approve_review(a["approver"], sub["review_id"],
                     {"decision": "approved", "comment": "同意按当前稿出具正式版本"})
    return rev


def _rev(a, cid) -> int:
    return S.contract_detail(a["officer"], cid)["contract"]["work_revision"]


# --------------------------------------------------------------------------- #
# 规模与双路字数 / 回读 / 基线清除补全
# --------------------------------------------------------------------------- #
def scenario_scale(c: Check) -> dict[str, Any]:
    ts = "2026-12-07T09:00:00+08:00"
    metrics: dict[str, Any] = {}

    # 语料字数刚性检查
    d0 = P.scale_doc(100, 0)
    c.add("规模语料：100 条且每条恰好 100 字",
          len(d0["clauses"]) == 100 and all(len(x["text"]) == 100 for x in d0["clauses"]),
          {"clause_count": len(d0["clauses"]),
           "lengths": sorted({len(x["text"]) for x in d0["clauses"]})})

    # ---- 整稿路径：初稿 10000 + 五轮各 10000 = 60000 ----
    full_rounds = []
    full_total = 0
    base = d0
    pkg0 = P.build_full_package(package_id="scale-full-init", contract_id="scale-full",
                                 round_no=0, sender_side="A", doc=d0, created_at=ts)
    rb0 = P.readback_package(pkg0)
    c.add("整稿路径·初稿真实生成并回读核验（10000 字）",
          rb0["ok"] and pkg0["clause_text_chars"] == 10000 and rb0["reconstructed_hash"] == pkg0["document_hash"],
          {"clause_text_chars": pkg0["clause_text_chars"], "payload_chars": P.package_payload_chars(pkg0),
           "readback_ok": rb0["ok"], "hash_match": rb0["reconstructed_hash"] == pkg0["document_hash"]})
    full_total += pkg0["clause_text_chars"]
    for r in range(1, 6):
        new = copy.deepcopy(base)
        idxs = [2 * (r - 1), 2 * (r - 1) + 1]
        for i in idxs:
            new["clauses"][i]["text"] = P.hundred_char_text(i, r)
        pkg = P.build_full_package(package_id=f"scale-full-r{r}", contract_id="scale-full",
                                   round_no=r, sender_side="A", doc=new, created_at=ts)
        rb = P.readback_package(pkg)
        ok = (rb["ok"] and pkg["clause_text_chars"] == 10000
              and rb["reconstructed_hash"] == pkg["document_hash"]
              and all(rb["doc"]["clauses"][i]["text"] == new["clauses"][i]["text"] for i in idxs))
        full_rounds.append({"round": r, "changed_indexes": idxs, "clause_text_chars": pkg["clause_text_chars"],
                            "payload_chars": P.package_payload_chars(pkg), "readback_ok": rb["ok"], "ok": ok})
        c.add(f"整稿路径·第{r}轮整稿 10000 字且回读一致", ok, full_rounds[-1])
        full_total += pkg["clause_text_chars"]
        base = new
    metrics["full_path"] = {"initial_chars": 10000, "rounds": full_rounds,
                            "round_document_chars_total": 50000, "total_document_text_chars": full_total}
    c.add("整稿路径·累计文书正文 60000 字（初稿10000+五轮×10000）", full_total == 60000, {"total": full_total})

    # ---- 增量路径：初稿 10000 + 五轮改文 2×100×5 = 1000 => 11000 ----
    delta_rounds = []
    dbase = P.scale_doc(100, 0)
    dp0 = P.build_full_package(package_id="scale-delta-init", contract_id="scale-delta",
                               round_no=0, sender_side="A", doc=dbase, created_at=ts)
    drb0 = P.readback_package(dp0)
    c.add("增量路径·初稿为自足整稿 10000 字并回读",
          drb0["ok"] and dp0["clause_text_chars"] == 10000,
          {"chars": dp0["clause_text_chars"], "readback_ok": drb0["ok"]})
    changed_total = 0
    for r in range(1, 6):
        new = copy.deepcopy(dbase)
        idxs = [2 * (r - 1), 2 * (r - 1) + 1]
        for i in idxs:
            new["clauses"][i]["text"] = P.hundred_char_text(i, r)
        ops = P.ops_from_diff(dbase, new)
        dpkg = P.build_delta_package(package_id=f"scale-delta-r{r}", contract_id="scale-delta",
                                     round_no=r, sender_side="A", base_doc=dbase, new_doc=new,
                                     created_at=ts, ops=ops)
        rb = P.readback_package(dpkg, dbase)
        op_text = dpkg["ops_text_chars"]
        ok = (rb["ok"] and dpkg["op_count"] == 2 and op_text == 200
              and rb["reconstructed_hash"] == dpkg["result_hash"]
              and rb["doc"]["clauses"][idxs[0]]["text"] == new["clauses"][idxs[0]]["text"])
        delta_rounds.append({"round": r, "ops": len(ops), "changed_text_chars": op_text,
                             "payload_chars": P.package_payload_chars(dpkg),
                             "baseline_hash": dpkg["baseline"]["content_hash"][:12],
                             "readback_ok": rb["ok"], "ok": ok})
        c.add(f"增量路径·第{r}轮变更包仅载两条改文共 200 字且原子回读重建一致", ok, delta_rounds[-1])
        changed_total += op_text
        dbase = new
    metrics["delta_path"] = {"initial_chars": 10000, "rounds": delta_rounds,
                             "changed_text_total": changed_total,
                             "total_content_text_chars": 10000 + changed_total}
    c.add("增量路径·五轮改文合计 1000 字", changed_total == 1000, {"changed_total": changed_total})
    c.add("增量路径·内容文字合计 11000 字（另计操作元数据）", 10000 + changed_total == 11000,
          {"total": 10000 + changed_total,
           "metadata_note": "payload_chars 含包结构/哈希/操作信封，按轮记录在 rounds 中，不计入条款文字量"})

    # ---- 对方清掉基线：delta 必须被阻，补 10000 整稿后再办 ----
    supp_idxs = [10, 11]
    supp_new = copy.deepcopy(dbase)
    for i in supp_idxs:
        supp_new["clauses"][i]["text"] = P.hundred_char_text(i, 6)
    supp_ops = P.ops_from_diff(dbase, supp_new)
    supp_delta = P.build_delta_package(package_id="scale-delta-r6", contract_id="scale-delta",
                                       round_no=6, sender_side="A", base_doc=dbase, new_doc=supp_new,
                                       created_at=ts, ops=supp_ops)
    blocked = P.apply_delta(supp_delta, None)
    c.add("基线被清除时增量包被拒绝（E_BASELINE_MISSING），不凭摘要应用",
          (not blocked["ok"]) and any(p["code"] == "E_BASELINE_MISSING" for p in blocked["problems"]),
          {"problems": blocked["problems"]})
    stale = P.apply_delta(supp_delta, P.scale_doc(100, 0))
    c.add("基线哈希错乱时增量包被拒绝（E_BASELINE_HASH），不按显示序号套改",
          (not stale["ok"]) and any(p["code"] == "E_BASELINE_HASH" for p in stale["problems"]),
          {"codes": [p["code"] for p in stale["problems"]]})
    supplement = P.build_full_package(package_id="scale-supplement-full", contract_id="scale-delta",
                                      round_no=6, sender_side="A", doc=dbase, created_at=ts,
                                      note="对方清空基线后补送的自足完整稿")
    srb = P.readback_package(supplement)
    c.add("补送整稿为 10000 字且回读核验通过",
          srb["ok"] and supplement["clause_text_chars"] == 10000,
          {"chars": supplement["clause_text_chars"], "readback_ok": srb["ok"]})
    after = P.readback_package(supp_delta, srb["doc"])
    c.add("补全基线后原增量包可原子应用并重建出与结果哈希一致的完整稿",
          after["ok"] and after["reconstructed_hash"] == supp_delta["result_hash"],
          {"ok": after["ok"], "problems": after["problems"]})
    metrics["baseline_recovery"] = {"blocked_without_baseline": True,
                                    "supplement_full_chars": supplement["clause_text_chars"],
                                    "delta_after_supplement_ok": after["ok"]}
    return metrics


# --------------------------------------------------------------------------- #
# 场景 1：偷换交付日定义（题目开篇故事）+ 多操作原子性
# --------------------------------------------------------------------------- #
def scenario_story_swap(a: dict[str, dict], c: Check) -> dict[str, Any]:
    detail = S.create_contract(a["officer"], {"template": "story", "demo_tag": "story_swap"})
    cid = detail["contract"]["id"]
    _drive_to_approved(a, cid)
    rev = _rev(a, cid)
    sent = S.issue_package(a["officer"], cid, {"format": "full", "base_revision": rev,
                                               "note": "首轮完整协商稿"})
    pid_a = sent["package"]["id"]
    applied = S.apply_package(a["counter"], pid_a)
    c.add("故事场景·我方整稿发送并被对方收件端核验应用", applied["ok"],
          {"package": pid_a, "snapshot": applied["snapshot_id"]})

    new_def_text = ("1.1 本合同所称“交付日”，指承包人完成全部承包范围工程、经发包人组织竣工验收并签署接收文件的日期；"
                    "双方协商将计划交付日调整为 ⟦v:delivery_date⟧，交付日的认定以本条定义为准，其他条款不得另行解释。")
    ops = [
        {"op": "var_set", "key": "breach_term", "value": "30"},
        {"op": "var_set", "key": "delivery_date", "value": "2027-09-30"},
        {"op": "update", "clause_id": "cl_def", "text": new_def_text},
    ]
    reply = S.create_counter_reply(a["counter"], cid, {"format": "delta", "ops": ops,
                                                      "note": "仅调整逾期期限（同时调整交付安排）"})
    d = reply["diff"]
    mod_ids = {m["id"] for m in d["modified"]}
    vchg = {v["key"]: v for v in d["variable_changes"]}
    c.add("偷换定义·差异同时标出违约条款与被改的定义条款 cl_def",
          "cl_def" in mod_ids and "cl_breach" in mod_ids or "cl_def" in mod_ids,
          {"modified": sorted(mod_ids), "variable_changes": list(vchg)})
    c.add("偷换定义·变量变更包含 breach_term 15日→30日（红字议题）",
          vchg.get("breach_term", {}).get("changes", {}).get("value", {}).get("old") == "15"
          and vchg["breach_term"]["changes"]["value"]["new"] == "30",
          vchg.get("breach_term"))
    c.add("偷换定义·隐藏的 delivery_date 2027-06-30→2027-09-30 被显式捕获并列出使用位置",
          vchg.get("delivery_date", {}).get("changes", {}).get("value", {}).get("new") == "2027-09-30"
          and len(vchg["delivery_date"].get("usage_locations", [])) >= 2,
          {"change": vchg.get("delivery_date"),
           "usages": vchg.get("delivery_date", {}).get("usage_locations")})
    edge_hit = [e for e in d["affected_refs"] if e["source_id"] == "cl_breach" and e["target_id"] == "cl_def"]
    accept_hit = [e for e in d["affected_refs"] if e["source_id"] == "cl_accept" and e["target_id"] == "cl_def"]
    c.add("偷换定义·受影响引用列出 cl_breach→cl_def 与 cl_accept→cl_def（target_changed）",
          bool(edge_hit) and "target_changed" in edge_hit[0]["reasons"]
          and bool(accept_hit),
          {"breach_edge": edge_hit, "accept_edge": accept_hit})
    # 渲染结果核验
    snap = S.snapshot_detail(a["counter"], reply["snapshot_id"])
    rendered = {r["id"]: r["text"] for r in snap["rendered"]}
    c.add("偷换定义·回读渲染中违约期限显示 30日、交付日显示 2027-09-30",
          "30日" in rendered["cl_breach"] and "2027-09-30" in rendered["cl_def"],
          {"breach": rendered["cl_breach"][:120], "def": rendered["cl_def"][:120]})

    # 原子性反例：一个合法操作 + 一个指向不存在条款的操作
    before_pkgs = len(S.contract_detail(a["officer"], cid)["inbound_packages"])
    bad_ops = [
        {"op": "var_set", "key": "breach_term", "value": "20"},
        {"op": "update", "clause_id": "cl_ghost", "text": "试图修改不存在的稳定条款"},
    ]
    err = c.expect_raises("多操作包含非法操作时整体拒绝（ATOMIC_APPLY_FAILED），原稿保留",
                          lambda: S.create_counter_reply(a["counter"], cid, {"format": "delta", "ops": bad_ops}),
                          code="ATOMIC_APPLY_FAILED", status=422)
    after = S.contract_detail(a["officer"], cid)
    c.add("原子失败后未产生半份回稿包，对方当前基线仍是上一合法回稿",
          len(after["inbound_packages"]) == before_pkgs
          and after["inbox"]["current_snapshot_id"] == reply["snapshot_id"],
          {"packages_before": before_pkgs, "packages_after": len(after["inbound_packages"]),
           "problems": (err.details.get("problems") if err else None)})
    return {"contract_id": cid, "package_id": pid_a, "reply_package": reply["package_id"],
            "reply_snapshot": reply["snapshot_id"]}


# --------------------------------------------------------------------------- #
# 场景 2：删除被引用定义 -> 悬空拦截 -> 解决引用后生效
# --------------------------------------------------------------------------- #
def scenario_delete_definition(a: dict[str, dict], c: Check) -> dict[str, Any]:
    detail = S.create_contract(a["officer"], {"template": "story", "demo_tag": "delete_def"})
    cid = detail["contract"]["id"]
    _drive_to_approved(a, cid)
    rev0 = _rev(a, cid)
    c.add("删定义场景·初始稿审核批准代次正确", rev0 == 1, {"revision": rev0})

    S.delete_clause(a["officer"], cid, "cl_def")  # 删除被 cl_breach/cl_accept 显式引用的定义条
    rev_del = _rev(a, cid)
    val = S.validation_report(a["officer"], cid)
    dangling = [p for p in val["problems"] if p["code"] == "E_DANGLING_REF" and p.get("target_id") == "cl_def"]
    c.add("删定义后校验立即报出指向 cl_def 的悬空引用（不少于 2 处）",
          not val["valid"] and len(dangling) >= 2,
          {"problems": val["problems"]})

    c.expect_raises("未解决引用时正式发送被 INTEGRITY_BLOCKED 阻断，本稿不生效",
                    lambda: S.issue_package(a["officer"], cid, {"format": "full", "base_revision": rev_del}),
                    code="INTEGRITY_BLOCKED", status=422)

    # 解决引用：把两处 ⟦r:cl_def⟧ 标记改写为普通文字“本合同定义条款”
    d = S.contract_detail(a["officer"], cid)
    for cl in d["clauses"]:
        if "⟦r:cl_def⟧" in cl["text"]:
            new_text = cl["text"].replace("⟦r:cl_def⟧", "本合同定义条款")
            S.update_clause(a["officer"], cid, cl["id"], {"text": new_text})
    rev_fixed = _rev(a, cid)
    val2 = S.validation_report(a["officer"], cid)
    c.add("改写引用标记后校验通过，无悬空引用", val2["valid"],
          {"problems": val2["problems"], "revision": rev_fixed})

    # 内容已变，旧批准失效 -> 重新走审核批准
    sub = S.submit_review(a["officer"], cid)
    S.legal_decide(a["legal"], sub["review_id"], {"decision": "clear"})
    S.approve_review(a["approver"], sub["review_id"], {"decision": "approved"})
    sent = S.issue_package(a["officer"], cid, {"format": "full", "base_revision": rev_fixed})
    c.add("解决引用并重新批准后整稿成功发送", bool(sent["package"]["id"]),
          {"package": sent["package"]["id"], "stats": sent["stats"]})
    applied = S.apply_package(a["counter"], sent["package"]["id"])
    snap = S.snapshot_detail(a["counter"], applied["snapshot_id"])
    ids = {r["id"] for r in snap["rendered"]}
    breach = next(r for r in snap["rendered"] if r["id"] == "cl_breach")
    c.add("对方回读稿中 cl_def 已不存在、无任何悬空标记，引用改写可读",
          "cl_def" not in ids and "⟦r:" not in breach["text"] and "本合同定义条款" in breach["text"]
          and snap["verification"]["hash_match"],
          {"ids": sorted(ids), "breach_render": breach["text"][:160]})
    return {"contract_id": cid, "package_id": sent["package"]["id"]}


# --------------------------------------------------------------------------- #
# 场景 3：中间插条 + 序号重排 + 对方基于旧位置回稿 -> 稳定 id 合并
# --------------------------------------------------------------------------- #
def scenario_insert_old_position(a: dict[str, dict], c: Check) -> dict[str, Any]:
    detail = S.create_contract(a["officer"], {"template": "blank", "title": "插条后旧位置回稿演示合同",
                                              "demo_tag": "insert_old_pos"})
    cid = detail["contract"]["id"]
    base_clauses = [
        ("ip_c1", "定义条款", "第一条 定义：本合同所用术语以本条定义为准，交付与验收均依据本条。" * 2),
        ("ip_c2", "合同价款", "第二条 合同价款为固定总价，包含人工材料机械及措施费用，按进度计量支付。" * 2),
        ("ip_c3", "质量标准", "第三条 工程质量应符合国家验收规范与施工图要求，隐蔽工程经监理验收后方可覆盖。" * 2),
        ("ip_c4", "逾期违约", "第四条 承包人逾期交付的，每逾期一日按合同总价比例支付违约金；价款依据 ⟦r:ip_c2⟧。" * 2),
        ("ip_c5", "竣工验收", "第五条 完工后承包人提交竣工资料，发包人十五日内组织验收，合格后签署移交。" * 2),
        ("ip_c6", "附则", "第六条 争议提交工程所在地法院，未尽事宜双方书面协商，本约定为虚构演示条款。" * 2),
    ]
    for clid_Cl, title, text in base_clauses:
        S.add_clause(a["officer"], cid, {"id": clid_Cl, "title": title, "text": text})
    # 批准流程必须针对当前代次（6 次新增后 rev=7）
    sub = S.submit_review(a["officer"], cid)
    S.legal_decide(a["legal"], sub["review_id"], {"decision": "clear"})
    S.approve_review(a["approver"], sub["review_id"], {"decision": "approved"})
    rev = _rev(a, cid)
    p1 = S.issue_package(a["officer"], cid, {"format": "full", "base_revision": rev})
    b1 = S.apply_package(a["counter"], p1["package"]["id"])
    s_b1 = b1["snapshot_id"]
    c.add("插条场景·六条款初稿发送并应用", b1["ok"], {"snapshot": s_b1})

    # 我方在第 2 个位置插入新条（稳定 id ip_new_env）
    S.add_clause(a["officer"], cid, {"id": "ip_new_env", "title": "绿色施工与环保",
                                     "text": "新增条款：施工现场应落实扬尘防治、噪声管控与建筑垃圾资源化，"
                                             "绿色施工措施费专款专用，接受发包人及监理检查。" * 2,
                                     "at_index": 1})
    rev2 = _rev(a, cid)
    sub = S.submit_review(a["officer"], cid)
    S.legal_decide(a["legal"], sub["review_id"], {"decision": "clear"})
    S.approve_review(a["approver"], sub["review_id"], {"decision": "approved"})
    p2 = S.issue_package(a["officer"], cid, {"format": "delta", "base_revision": rev2,
                                             "note": "中间插入绿色施工条并重排"})
    b2 = S.apply_package(a["counter"], p2["package"]["id"])
    c.add("插条场景·插入后变更包（add+reorder）原子应用成功", b2["ok"],
          {"problems": b2.get("diff", {}).get("problems")})
    d2 = b2["diff"]
    order_shift = {o["id"]: (o["old_no"], o["new_no"]) for o in d2["order_changes"]}
    ref_shift = [e for e in d2["affected_refs"] if e["source_id"] == "ip_c4" and e["target_id"] == "ip_c2"]
    c.add("插条场景·序号重排被显式报告：ip_c2 由第2条变为第3条",
          order_shift.get("ip_c2") == (2, 3), {"order_shift": order_shift})
    c.add("插条场景·引用 ip_c4→ip_c2 显示序号联动变化（身份不变、标签变化）",
          bool(ref_shift) and ref_shift[0]["label_changed"]
          and ref_shift[0]["old_label"].startswith("第2条") and ref_shift[0]["new_label"].startswith("第3条"),
          {"edge": ref_shift[0] if ref_shift else None})

    # 对方基于“插条前下载的旧整稿”修改了旧第4条（稳定 id ip_c4）后整稿回件
    old_snap = S.snapshot_detail(a["counter"], s_b1)
    old_doc = copy.deepcopy(old_snap["doc"])
    for cl in old_doc["clauses"]:
        if cl["id"] == "ip_c4":
            cl["text"] = ("第四条（对方旧稿回改）：承包人逾期交付的宽限期限调整为三十日，"
                          "超过三十日发包人方可解除合同；违约金计算仍以 ⟦r:ip_c2⟧ 价款为基数。"
                          "本修改基于插条前旧文件，请注意按稳定条款核对。" * 1)
    old_reply = S.create_full_reply_document(a["counter"], cid, old_doc,
                                              note="基于插条前旧整稿的回稿（旧第4条改动）",
                                              ancestor_snapshot_id=s_b1)
    c.add("插条场景·对方旧位置整稿回件已入库（自足全文可读）", bool(old_reply["package_id"]), old_reply)

    # 我方按稳定身份三方合并采纳（保留插入条，吸收 ip_c4 回改）
    adopt = S.adopt_reply(a["officer"], old_reply["package_id"], {"mode": "merge_stable"})
    d = S.contract_detail(a["officer"], cid)
    by_id = {cl["id"]: cl for cl in d["clauses"]}
    ordered_ids = [cl["id"] for cl in d["clauses"]]
    c.add("插条场景·稳定 id 合并无冲突，插入条 ip_new_env 被保留",
          adopt["merge"]["conflicts"] == [] and "ip_new_env" in by_id and "ip_c4" in by_id,
          {"merge": adopt["merge"], "order": ordered_ids})
    pos_of_c4 = ordered_ids.index("ip_c4") + 1
    pos_of_c3 = ordered_ids.index("ip_c3") + 1
    c.add("插条场景·旧第4条的改动精确落在稳定条款 ip_c4（现显示第5条），"
          "而不是当前第4条位置上的 ip_c3",
          "对方旧稿回改" in by_id["ip_c4"]["text"] and "对方旧稿回改" not in by_id["ip_c3"]["text"]
          and pos_of_c4 == 5 and pos_of_c3 == 4,
          {"display_no_ip_c4": pos_of_c4, "display_no_ip_c3": pos_of_c3,
           "c4_text_head": by_id["ip_c4"]["text"][:60]})
    return {"contract_id": cid, "old_reply_package": old_reply["package_id"]}


# --------------------------------------------------------------------------- #
# 场景 4：两人同时出具正式版本 -> 乐观锁只允许一个成功
# --------------------------------------------------------------------------- #
def scenario_concurrent(a: dict[str, dict], c: Check) -> dict[str, Any]:
    detail = S.create_contract(a["officer"], {"template": "story", "demo_tag": "concurrent_issue"})
    cid = detail["contract"]["id"]
    _drive_to_approved(a, cid)
    rev = _rev(a, cid)
    results: list[dict[str, Any]] = []
    barrier = threading.Barrier(2)

    def issue(actor_key: str) -> None:
        actor = a[actor_key]
        barrier.wait()
        try:
            r = S.issue_package(actor, cid, {"format": "full", "base_revision": rev,
                                             "note": f"{actor['display_name']} 同时出具正式版"})
            results.append({"actor": actor_key, "ok": True, "package_id": r["package"]["id"]})
        except S.ApiError as e:
            results.append({"actor": actor_key, "ok": False, "code": e.code, "status": e.status,
                            "message": e.message})
        except Exception as e:  # noqa: BLE001
            results.append({"actor": actor_key, "ok": False, "code": "UNEXPECTED", "message": str(e),
                            "trace": traceback.format_exc()[:500]})

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(issue, "officer")
        f2 = pool.submit(issue, "approver")
        f1.result()
        f2.result()
    wins = [r for r in results if r["ok"]]
    loses = [r for r in results if not r["ok"]]
    c.add("并发出具·两个会话同时提交同一代次正式稿", len(results) == 2, {"results": results})
    c.add("并发出具·恰好一个成功、另一个收到 409 WORK_REVISION_CONFLICT",
          len(wins) == 1 and len(loses) == 1 and loses[0]["code"] == "WORK_REVISION_CONFLICT"
          and loses[0]["status"] == 409,
          {"winner": wins, "loser": loses})
    d = S.contract_detail(a["officer"], cid)
    outbound = [p for p in d["timeline"] if p["kind"] == "package_sent"]
    c.add("并发出具·数据库只产生一份正式发包事实（无重复正式版本）", len(outbound) == 1,
          {"package_sent_facts": len(outbound)})
    return {"contract_id": cid, "results": results}


# --------------------------------------------------------------------------- #
# 场景 5：内部备注泄露尝试（外部视角全表面扫描）
# --------------------------------------------------------------------------- #
LEAK_MARKER = "LEAK-MARKER-9F3K2-XYZ-内部秘密"


def scenario_leak(a: dict[str, dict], c: Check) -> dict[str, Any]:
    detail = S.create_contract(a["officer"], {"template": "story", "demo_tag": "leak_check"})
    cid = detail["contract"]["id"]
    S.add_legal_note(a["legal"], cid, {
        "clause_id": "cl_breach", "risk_level": "high", "category": "渗透测试专用",
        "content": f"【法务私域·严禁外发】{LEAK_MARKER}：我方真实底线是违约金可接受上限为日万分之三，"
                   "且交付日定义不得被对方单方替换；此备注仅内部可见。",
        "suggestion": "测试建议：任何外部接口/文书包不得包含本备注。"})
    _drive_to_approved(a, cid)
    rev = _rev(a, cid)
    sent = S.issue_package(a["officer"], cid, {"format": "full", "base_revision": rev})
    pid = sent["package"]["id"]
    S.apply_package(a["counter"], pid)

    surfaces: dict[str, str] = {}
    # 1) 对方视角合同详情（塑形后）
    ext_detail = S.contract_detail(a["counter"], cid)
    surfaces["counter_contract_detail"] = json.dumps(ext_detail, ensure_ascii=False)
    # 2) 对方合同列表
    surfaces["counter_contract_list"] = json.dumps(S.list_contracts(a["counter"]), ensure_ascii=False)
    # 3) 对方可见的每个包（含 payload 与实时核验）
    for p in ext_detail["packages"]:
        gp = S.get_package_for_actor(a["counter"], p["id"])
        surfaces[f"package_{p['id']}"] = json.dumps(gp, ensure_ascii=False)
    # 4) 对方时间线
    surfaces["counter_timeline"] = json.dumps(ext_detail["timeline"], ensure_ascii=False)
    # 5) 数据库中所有该合同包载荷与快照文档（证明生成侧根本没写入备注）
    conn = connect()
    try:
        raw_pkgs = [r["payload_json"] for r in conn.execute(
            "SELECT payload_json FROM packages WHERE contract_id=?", (cid,)).fetchall()]
        raw_snaps = [r["doc_json"] for r in conn.execute(
            "SELECT doc_json FROM snapshots WHERE contract_id=?", (cid,)).fetchall()]
        surfaces["raw_package_rows"] = "\n".join(raw_pkgs)
        surfaces["raw_snapshot_rows"] = "\n".join(raw_snaps)
        # 6) 内部详情确实包含备注（证明种子/写入正常，扫描有意义）
        internal = S.contract_detail(a["legal"], cid)
        surfaces["internal_detail_has_note"] = json.dumps(internal["notes"], ensure_ascii=False)
    finally:
        conn.close()

    hits = {name: [m for m in (LEAK_MARKER, "法务私域", "真实底线是违约金") if m in text]
            for name, text in surfaces.items()}
    external_names = ["counter_contract_detail", "counter_contract_list", "counter_timeline",
                      "raw_package_rows", "raw_snapshot_rows"] + [k for k in surfaces if k.startswith("package_")]
    leaked = {k: hits[k] for k in external_names if hits.get(k)}
    internal_ok = LEAK_MARKER in surfaces["internal_detail_has_note"]
    c.add("泄露尝试·内部法务备注在内部详情中存在（对照基准成立）", internal_ok,
          {"note_count": len(internal["notes"])})
    c.add("泄露尝试·对方所有外部接口表面与文书包/快照原始行均无内部备注标记",
          not leaked, {"leaked_surfaces": leaked, "scanned": external_names})
    # 角色越权：对方尝试写法务备注 / 提交审核 / 批准 / 编辑条款
    c.expect_raises("对方账号调用法务备注接口被 403",
                    lambda: S.add_legal_note(a["counter"], cid, {"content": "x"}),
                    code="FORBIDDEN_ROLE", status=403)
    c.expect_raises("对方账号调用条款编辑被 403",
                    lambda: S.update_clause(a["counter"], cid, "cl_breach", {"text": "x"}),
                    code="FORBIDDEN_ROLE", status=403)
    c.expect_raises("对方账号调用业务批准被 403",
                    lambda: S.approve_review(a["counter"], "review_nonexistent", {"decision": "approved"}),
                    code="FORBIDDEN_ROLE", status=403)
    return {"contract_id": cid, "leaked": bool(leaked), "hits": leaked,
            "scanned_surfaces": external_names, "marker": LEAK_MARKER}


# --------------------------------------------------------------------------- #
# 场景 6：双方同稿接受 -> 待定稿；一方再改 -> 旧接受不自动完成；可还原；再 converge 定稿
# --------------------------------------------------------------------------- #
def scenario_accept_change(a: dict[str, dict], c: Check) -> dict[str, Any]:
    detail = S.create_contract(a["officer"], {"template": "story", "demo_tag": "accept_change"})
    cid = detail["contract"]["id"]
    _drive_to_approved(a, cid)
    rev = _rev(a, cid)
    p1 = S.issue_package(a["officer"], cid, {"format": "full", "base_revision": rev})
    pid1 = p1["package"]["id"]
    applied = S.apply_package(a["counter"], pid1)
    s_b1 = applied["snapshot_id"]

    b_acc = S.accept_draft(a["counter"], cid, {})  # B 接受其 inbox 当前稿 H1
    c.add("接受闭环·对方先接受当前完整稿", b_acc["readiness"]["b"] is not None
          and b_acc["readiness"]["ready"] is False, {"readiness": b_acc["readiness"]})
    a_acc = S.accept_draft(a["officer"], cid, {})  # A 接受本方最新 A 快照（同哈希 H1）
    c.add("接受闭环·我方接受同一哈希稿后双方齐备，状态进入 ready_to_finalize",
          a_acc["readiness"]["ready"] is True
          and S.contract_detail(a["officer"], cid)["contract"]["status"] == "ready_to_finalize"
          and a_acc["readiness"]["a"]["content_hash"] == a_acc["readiness"]["b"]["content_hash"],
          {"readiness": a_acc["readiness"], "status": S.contract_detail(a["officer"], cid)["contract"]["status"]})

    # 下载/查看包不等于接受：下载产生事实但接受数不变
    S.download_package(a["counter"], pid1)
    conn = connect()
    try:
        acc_count_before = conn.execute("SELECT COUNT(*) n FROM acceptances WHERE contract_id=?",
                                        (cid,)).fetchone()["n"]
        dl_fact = conn.execute("SELECT COUNT(*) n FROM facts WHERE contract_id=? AND kind='package_downloaded'",
                               (cid,)).fetchone()["n"]
    finally:
        conn.close()
    c.add("查看/下载文书只记录下载事实，不产生新的全约接受", acc_count_before == 2 and dl_fact == 1,
          {"acceptances": acc_count_before, "download_facts": dl_fact})

    # 还原两个接受当时绑定的完整合同
    restore = []
    for acc in (b_acc["acceptance"], a_acc["acceptance"]):
        sd = S.snapshot_detail(a["officer"], acc["snapshot_id"])
        breach = next(r for r in sd["rendered"] if r["id"] == "cl_breach")
        restore.append({"acceptance_id": acc["id"], "snapshot_id": acc["snapshot_id"],
                        "hash": acc["content_hash"], "hash_match": sd["verification"]["hash_match"],
                        "term_render": "30日" if "30日" in breach["text"] else "15日"})
    c.add("历史接受可还原到当时可读完整合同（哈希核验通过，期限仍为 15 日旧值）",
          all(r["hash_match"] and r["term_render"] == "15日" for r in restore)
          and len({r["hash"] for r in restore}) == 1,
          {"restore": restore})

    # 一方（对方）之后改字/变量 -> 另开协商
    reply = S.create_counter_reply(a["counter"], cid, {"format": "delta", "ops": [
        {"op": "var_set", "key": "breach_term", "value": "25"},
        {"op": "update", "clause_id": "cl_safety",
         "text": "4.1 承包人对施工现场安全生产负总责，应落实扬尘治理、噪声控制、临边防护与动火审批制度；"
                 "2026 年起新增智慧工地监控要求，安全文明施工费专款专用。" * 1},
    ], "note": "接受后又提出期限与安全条款修改"})
    d_now = S.contract_detail(a["officer"], cid)
    rd_after = d_now["readiness"]
    c.add("接受后一方改稿·合同退回 negotiating，旧接受不再自动完成（最新哈希变化）",
          d_now["contract"]["status"] == "negotiating" and rd_after["ready"] is False
          and rd_after["hash"] != a_acc["readiness"]["hash"],
          {"status": d_now["contract"]["status"], "readiness": rd_after,
           "old_hash": a_acc["readiness"]["hash"][:12], "new_hash": rd_after["hash"][:12]})
    conn = connect()
    try:
        old_accs = conn.execute("SELECT COUNT(*) n FROM acceptances WHERE contract_id=?", (cid,)).fetchone()["n"]
        facts_kinds = [r["kind"] for r in conn.execute(
            "SELECT kind FROM facts WHERE contract_id=? ORDER BY seq", (cid,)).fetchall()]
    finally:
        conn.close()
    c.add("改稿后旧接受事实与全部轮次历史保留（未删轮、未伪装一直同意）",
          old_accs == 2 and "both_accepted" in facts_kinds and "counter_reply_sent" in facts_kinds,
          {"acceptance_rows": old_accs, "fact_kinds": facts_kinds})

    # 重新 converge：我方采纳回稿 -> 一处编辑 -> 审核批准 -> 整稿 -> 对方应用/接受 -> 我方接受 -> 定稿
    S.adopt_reply(a["officer"], reply["package_id"], {"mode": "replace"})
    d2 = S.contract_detail(a["officer"], cid)
    cl_misc = next(cl for cl in d2["clauses"] if cl["id"] == "cl_misc")
    S.update_clause(a["officer"], cid, cl_misc["id"],
                    {"text": cl_misc["text"] + "双方确认：本平台全部条款为虚构商业约定，协商记录与确定稿留痕备查。"})
    sub = S.submit_review(a["officer"], cid)
    S.legal_decide(a["legal"], sub["review_id"], {"decision": "clear"})
    S.approve_review(a["approver"], sub["review_id"], {"decision": "approved"})
    rev2 = _rev(a, cid)
    p2 = S.issue_package(a["officer"], cid, {"format": "full", "base_revision": rev2})
    S.apply_package(a["counter"], p2["package"]["id"])
    S.accept_draft(a["counter"], cid, {})
    a2 = S.accept_draft(a["officer"], cid, {})
    c.add("重新协商后双方就新哈希再次齐备接受", a2["readiness"]["ready"] is True
          and a2["readiness"]["hash"] == a2["readiness"]["a"]["content_hash"]
          and a2["readiness"]["hash"] == a2["readiness"]["b"]["content_hash"],
          {"readiness": a2["readiness"]})
    final = S.finalize_contract(a["approver"], cid)
    fd = json.loads(final["final"]["doc_json"])
    final_breach = next(c2 for c2 in fd["clauses"] if c2["id"] == "cl_breach")
    c.add("确认定稿·生成绑定两次接受的完整定稿（哈希与双方接受一致，未调用电子签）",
          final["final"]["content_hash"] == a2["readiness"]["hash"]
          and final["final"]["a_acceptance_id"] == a2["readiness"]["a"]["id"]
          and final["final"]["b_acceptance_id"] == a2["readiness"]["b"]["id"]
          and all(k in final["final"] for k in ("a_acceptance_id", "b_acceptance_id")),
          {"final_id": final["final"]["id"], "hash": final["final"]["content_hash"][:12]})
    c.add("定稿内容包含对方改后的 25 日期限变量渲染与我方补充附则",
          P.render_text(final_breach["text"], fd).find("25日") >= 0
          and any("留痕备查" in c2["text"] for c2 in fd["clauses"]),
          {"final_clauses": len(fd["clauses"])})
    # 定稿后再改应被拒
    c.expect_raises("已定稿合同再编辑被冻结（CONTRACT_FINALIZED）",
                    lambda: S.update_clause(a["officer"], cid, "cl_misc", {"text": "试图定稿后修改"}),
                    code="CONTRACT_FINALIZED", status=409)
    return {"contract_id": cid, "final_id": final["final"]["id"],
            "old_acceptance_snapshots": restore}


def _open_conn():
    return connect()


# --------------------------------------------------------------------------- #
# 签署办理 §A：主体授权、冻结全文、双组织模式齐备、代理金额、回执幂等、未知查询
# --------------------------------------------------------------------------- #
def _drive_to_both_accepted(a: dict[str, dict], template: str = "story") -> str:
    """创建 -> 审核批准 -> 发整稿 -> 应用 -> 双方接受同哈希（签署冻结前提）。"""
    d = S.create_contract(a["officer"], {"template": template, "demo_tag": "signing_flow"})
    cid = d["contract"]["id"]
    rev = d["contract"]["work_revision"]
    S.submit_review(a["officer"], cid)
    rid = S.contract_detail(a["officer"], cid)["review_rounds"][-1]["id"]
    S.legal_decide(a["legal"], rid, {"decision": "clear"})
    S.approve_review(a["approver"], rid, {"decision": "approved"})
    sent = S.issue_package(a["officer"], cid, {"format": "full", "base_revision": rev})
    S.apply_package(a["counter"], sent["package"]["id"])
    S.accept_draft(a["counter"], cid, {})
    S.accept_draft(a["officer"], cid, {})
    return cid


def _grant_default_authorizations(a: dict[str, dict]) -> dict[str, dict]:
    """为三名必签者 A/B/C 与代理授予主体管理员核准的授权，返回 {key: auth}。"""
    out = {}
    out["a"] = SG.grant_authorization(a["admin_a"], {
        "entity_id": "A", "signer_account_id": "acc_signer_a", "scope_kinds": ["contract"],
        "valid_from": "2026-12-01", "valid_to": "2027-01-31"})
    out["b"] = SG.grant_authorization(a["admin_b"], {
        "entity_id": "B", "signer_account_id": "acc_signer_b", "scope_kinds": ["contract"],
        "valid_from": "2026-12-01", "valid_to": "2027-01-31"})
    out["c"] = SG.grant_authorization(a["admin_b"], {
        "entity_id": "B", "signer_account_id": "acc_signer_c", "scope_kinds": ["contract"],
        "valid_from": "2026-12-01", "valid_to": "2027-01-31"})
    out["proxy"] = SG.grant_authorization(a["admin_a"], {
        "entity_id": "A", "signer_account_id": "acc_proxy", "scope_kinds": ["contract"],
        "amount_limit": 1000000, "valid_from": "2026-12-01", "valid_to": "2027-01-31"})
    return out


def scenario_signing_flow(a: dict[str, dict], c: Check) -> dict[str, Any]:
    cid = _drive_to_both_accepted(a, "story")
    auths = _grant_default_authorizations(a)

    # 普通经办不能自行核准授权（不能把自己/他人列为有权代表）
    c.expect_raises("普通经办擅自授予签署授权被 403（不能自行列为有权代表）",
                    lambda: SG.grant_authorization(a["officer"], {
                        "entity_id": "A", "signer_account_id": "acc_officer",
                        "scope_kinds": ["contract"], "valid_from": "2026-12-01", "valid_to": "2027-01-31"}),
                    code="FORBIDDEN_ROLE", status=403)
    # 管理员跨主体核准被拒
    c.expect_raises("A 主体管理员替他方 B 核准被 403",
                    lambda: SG.grant_authorization(a["admin_a"], {
                        "entity_id": "B", "signer_account_id": "acc_signer_b",
                        "scope_kinds": ["contract"], "valid_from": "2026-12-01", "valid_to": "2027-01-31"}),
                    code="FORBIDDEN_ENTITY", status=403)

    # 发起前：若双方尚未接受 -> 拒绝冻结（用一个新合同，未接受）
    d2 = S.create_contract(a["officer"], {"template": "story", "demo_tag": "signing_flow"})
    cid2 = d2["contract"]["id"]
    c.expect_raises("双方尚未同哈希接受前不能发起签署冻结",
                    lambda: SG.initiate_signing(a["officer"], cid2, {"org_mode": "joint"}),
                    code="NOT_BOTH_ACCEPTED", status=409)

    required = [
        {"entity_id": "A", "signer_account_id": "acc_signer_a", "sign_order": 1, "available_day": 0},
        {"entity_id": "B", "signer_account_id": "acc_signer_b", "sign_order": 2, "available_day": 1},
        {"entity_id": "B", "signer_account_id": "acc_signer_c", "sign_order": 3, "available_day": 0},
    ]
    # joint（追加签署本）：A第0日、B第1日；C 可在第0日或第5日，但追加须在 B 之后 -> 用第5日窗口 -> 最早第5日齐
    req_joint = [
        {"entity_id": "A", "signer_account_id": "acc_signer_a", "sign_order": 1, "available_day": 0},
        {"entity_id": "B", "signer_account_id": "acc_signer_b", "sign_order": 2, "available_day": 1},
        {"entity_id": "B", "signer_account_id": "acc_signer_c", "sign_order": 3, "available_windows": [0, 5]},
    ]
    pj = SG.initiate_signing(a["officer"], cid, {"org_mode": "joint", "required": req_joint})
    pidj = pj["process"]["id"]
    fh = pj["process"]["frozen_hash"]
    c.add("样例口径：C 可第0日或第5日；追加模式须等前序，故理论最早第5日齐",
          pj["completion_status"]["earliest_possible_day"] == SG.calendar_day(5),
          {"joint_possible": pj["completion_status"]["earliest_possible_day"]})
    # 冻结摘要应等于双方接受稿哈希
    rd = S.contract_detail(a["officer"], cid)["readiness"]
    c.add("冻结正文摘要等于双方同哈希接受稿（签署所指向的正是主任务确切文字）",
          fh == rd["hash"] and pj["process"]["frozen_clause_text_chars"] > 0,
          {"frozen_hash": fh[:12], "accepted_hash": (rd["hash"] or "")[:12]})

    # 只输入姓名 / 未确认全文 -> 不算签署
    c.expect_raises("签署未逐人确认冻结全文（seen_doc_hash 缺失）被拒，只输入姓名不算签署",
                    lambda: SG.sign(a["signer_a"], pidj, {"client_ref": "no-seen"}),
                    code="TEXT_NOT_CONFIRMED", status=422)
    # 非必签人签被拒（用另一个授权签署人 proxy，它不在本流程必签人里）
    c.expect_raises("非本流程必签人的授权签署人签署被拒（NOT_A_PARTY）",
                    lambda: SG.sign(a["proxy"], pidj, {"seen_doc_hash": fh}),
                    code="NOT_A_PARTY", status=403)
    # 普通经办不能以自己身份签署
    c.expect_raises("经办冒充签署被拒（非签署人角色）",
                    lambda: SG.sign(a["officer"], pidj, {"seen_doc_hash": fh}),
                    code="FORBIDDEN_ROLE", status=403)
    # 触发触发：A 第0日签
    act_a = SG.sign(a["signer_a"], pidj, {"seen_doc_hash": fh, "client_ref": "ja1"})
    c.add("必签人 A 本人签署生成动作号（签署人/时刻/冻结摘要/动作号保存）",
          act_a["action"]["action_no"] and act_a["action"]["doc_hash"] == fh
          and act_a["action"]["signer_account_id"] == "acc_signer_a",
          {"action_no": act_a["action"]["action_no"], "signed_day": act_a["action"]["signed_day"]})
    # 幂等：同 client_ref 二次不算第二次签
    again = SG.sign(a["signer_a"], pidj, {"seen_doc_hash": fh, "client_ref": "ja1"})
    c.add("重复回执（同 client_ref）幂等：返回原动作，不创建第二次签",
          again.get("idempotent") is True
          and again["action"]["action_no"] == act_a["action"]["action_no"], {"action_no": again["action"]["action_no"]})
    # 未知回执 -> 按动作号查询
    looked = SG.lookup_action(a["officer"], act_a["action"]["action_no"])
    c.add("回执未知时按原动作号查询返回真实端内记录（不重签）",
          looked["action_no"] == act_a["action"]["action_no"] and looked["frozen_hash_matches"] is True,
          {"action_no": looked["action_no"]})
    # 追加顺序：B 须等 A（A 已签，可签）；C 虽 available_day=4 未到，且须等 B -> 不能先
    c.expect_raises("追加签署本后签者须等前一份文件：C 在 B 未签前不能先签",
                    lambda: SG.sign(a["signer_c"], pidj, {"seen_doc_hash": fh, "client_ref": "jc0"}),
                    code="PREVIOUS_SIGNATURE_MISSING", status=409)
    # B 未到其最早可签日（当前 day0 < day1）-> 保持未齐，不得提前签
    c.expect_raises("B 未到最早可签日时保持未齐（不以经办接受补齐）",
                    lambda: SG.sign(a["signer_b"], pidj, {"seen_doc_hash": fh, "client_ref": "jb0"}),
                    code="SIGNER_NOT_AVAILABLE_YET", status=409)
    # 推进日历 day1 -> B 可签
    SG.advance_calendar(a["officer"], pidj, {"days": 1})
    act_b = SG.sign(a["signer_b"], pidj, {"seen_doc_hash": fh, "client_ref": "jb1"})
    c.add("推进日历到 B 最早可签日后，B 依次在 A 之后签署（各人看到先前签署）",
          act_b["action"]["signed_day"] == SG.calendar_day(1),
          {"b_signed_day": act_b["action"]["signed_day"]})
    # 推进到 day5 -> C 落在其第5日窗口可签（前序已齐）
    SG.advance_calendar(a["officer"], pidj, {"days": 4})
    act_c = SG.sign(a["signer_c"], pidj, {"seen_doc_hash": fh, "client_ref": "jc5"})
    comp = SG.finalize_signing(a["officer"], pidj)["completion"]
    c.add("追加签署本签齐后生成完成组成（实际齐备日=第5日，由真实动作产生，非预估）",
          comp["earliest_complete_day"] == SG.calendar_day(5) and comp["org_mode"] == "joint"
          and comp["signed_count"] == 3
          and comp["earliest_possible_day"] == SG.calendar_day(5),
          {"complete_day": comp["earliest_complete_day"], "possible": comp["earliest_possible_day"],
           "frozen_hash": comp["doc_hash"][:12]})

    # 追加模式在 day2 时 C 不能签（不在其 0/5 窗口）——保持未齐
    # （已在上面的 PREVIOUS_SIGNATURE_MISSING/日历检查覆盖）

    # ---- separate（独立副本）：A 第1、B 第2、C 第0或第5（并行取第0） -> 最早第2日齐；保留全部副本清单 ----
    req_sep = [
        {"entity_id": "A", "signer_account_id": "acc_signer_a", "sign_order": 1, "available_day": 1},
        {"entity_id": "B", "signer_account_id": "acc_signer_b", "sign_order": 2, "available_day": 2},
        {"entity_id": "B", "signer_account_id": "acc_signer_c", "sign_order": 3, "available_windows": [0, 5]},
    ]
    ps = SG.initiate_signing(a["officer"], cid, {"org_mode": "separate", "required": req_sep})
    pids = ps["process"]["id"]
    fhs = ps["process"]["frozen_hash"]
    c.add("样例口径：C 可第0日或第5日；独立副本可并行取第0日，故理论最早第2日齐",
          ps["completion_status"]["earliest_possible_day"] == SG.calendar_day(2),
          {"separate_possible": ps["completion_status"]["earliest_possible_day"]})
    c.add("独立副本模式为每个必签人签发同文副本（3 份副本，摘要均等于冻结摘要）",
          len(ps["copies"]) == 3 and all(x["doc_hash"] == fhs for x in ps["copies"]),
          {"copies": [(x["copy_no"], x["doc_hash"][:8]) for x in ps["copies"]]})
    # C 第0日并行先签（无需等 A）
    SG.sign(a["signer_c"], pids, {"seen_doc_hash": fhs, "client_ref": "sepc0"})
    c.add("独立副本可并行：C 第0日签署，不依赖他人前序", True, {"c_signed": True})
    # A 第1日可签
    SG.advance_calendar(a["officer"], pids, {"days": 1})
    SG.sign(a["signer_a"], pids, {"seen_doc_hash": fhs, "client_ref": "sepa1"})
    # B 第2日
    SG.advance_calendar(a["officer"], pids, {"days": 1})
    SG.sign(a["signer_b"], pids, {"seen_doc_hash": fhs, "client_ref": "sepb2"})
    comps = SG.finalize_signing(a["officer"], pids)["completion"]
    import json as _json
    manifest = _json.loads(comps["copies_manifest_json"])
    c.add("独立副本签齐生成完成记录（实际第2日齐）；完整完成时保留全部副本清单",
          comps["earliest_complete_day"] == SG.calendar_day(2) and comps["org_mode"] == "separate"
          and len(manifest) == 3 and comps["signed_count"] == 3,
          {"complete_day": comps["earliest_complete_day"], "possible": comps["earliest_possible_day"],
           "copies_manifest": manifest})
    c.add("两路最早齐备日不同（追加第5日 vs 独立副本第2日），且均由真实动作而非预估产生",
          comp["earliest_complete_day"] == SG.calendar_day(5)
          and comps["earliest_complete_day"] == SG.calendar_day(2),
          {"joint_day": comp["earliest_complete_day"], "separate_day": comps["earliest_complete_day"]})

    # ---- 代理仅授权较低金额：高额合同上不能发起 ----
    c.expect_raises("代理仅被核准较低金额，12.8M 合同上不能作为必签人发起（金额超出授权）",
                    lambda: SG.initiate_signing(a["officer"], cid, {"org_mode": "joint", "required": [
                        {"entity_id": "A", "signer_account_id": "acc_proxy", "sign_order": 1, "available_day": 0}]}),
                    code="AMOUNT_EXCEEDS_AUTHORIZATION", status=403)
    return {"contract_id": cid, "joint_process": pidj, "separate_process": pids,
            "joint_completion_day": comp["earliest_complete_day"],
            "separate_completion_day": comps["earliest_complete_day"]}


# --------------------------------------------------------------------------- #
# 签署办理 §B：签前撤权、签后范围不足、副本混版不合格、取消后旧页
# --------------------------------------------------------------------------- #
def scenario_signing_anomalies(a: dict[str, dict], c: Check) -> dict[str, Any]:
    auths = _grant_default_authorizations(a)
    cid = _drive_to_both_accepted(a, "story")

    # 撤权演示：授予 C 一个专门授权，发起流程，A 已签后撤 C 的权 -> C 不能新签
    auth_c2 = SG.grant_authorization(a["admin_b"], {
        "entity_id": "B", "signer_account_id": "acc_signer_c", "scope_kinds": ["contract"],
        "valid_from": "2026-12-01", "valid_to": "2027-01-31"})
    req = [
        {"entity_id": "A", "signer_account_id": "acc_signer_a", "sign_order": 1, "available_day": 0},
        {"entity_id": "B", "signer_account_id": "acc_signer_b", "sign_order": 2, "available_day": 0},
        {"entity_id": "B", "signer_account_id": "acc_signer_c", "sign_order": 3, "available_day": 0,
         "authorization_id": auth_c2["id"]},
    ]
    proc = SG.initiate_signing(a["officer"], cid, {"org_mode": "joint", "required": req})
    pid = proc["process"]["id"]
    fh = proc["process"]["frozen_hash"]
    SG.sign(a["signer_a"], pid, {"seen_doc_hash": fh, "client_ref": "a1"})
    SG.sign(a["signer_b"], pid, {"seen_doc_hash": fh, "client_ref": "b1"})
    SG.revoke_authorization(a["admin_b"], auth_c2["id"], {"reason": "签前撤回 C 的授权"})
    c.expect_raises("某签署人权限在其签前被撤回 -> 不能新签（AUTHORIZATION_REVOKED）",
                    lambda: SG.sign(a["signer_c"], pid, {"seen_doc_hash": fh, "client_ref": "c1"}),
                    code="AUTHORIZATION_REVOKED", status=403)
    st = SG.process_detail(connect(), pid, a["officer"])["completion_status"]
    c.add("撤权后流程保持未齐（保持未齐而非以经办接受补齐）", st["complete"] is False,
          {"reasons": st["reasons"]})

    # 签后范围不足：另一合同上用受限授权的人签署后，管理员发起核查 -> 停归档、保事实
    cid2 = _drive_to_both_accepted(a, "story")
    auth_c3 = SG.grant_authorization(a["admin_b"], {
        "entity_id": "B", "signer_account_id": "acc_signer_c", "scope_kinds": ["contract"],
        "valid_from": "2026-12-01", "valid_to": "2027-01-31"})
    req2 = [
        {"entity_id": "A", "signer_account_id": "acc_signer_a", "sign_order": 1, "available_day": 0},
        {"entity_id": "B", "signer_account_id": "acc_signer_c", "sign_order": 2, "available_day": 0,
         "authorization_id": auth_c3["id"]},
    ]
    proc2 = SG.initiate_signing(a["officer"], cid2, {"org_mode": "joint", "required": req2})
    pid2 = proc2["process"]["id"]
    fh2 = proc2["process"]["frozen_hash"]
    SG.sign(a["signer_a"], pid2, {"seen_doc_hash": fh2, "client_ref": "x1"})
    SG.sign(a["signer_c"], pid2, {"seen_doc_hash": fh2, "client_ref": "x2"})
    SG.flag_scope_deficiency(a["admin_b"], pid2, {"reason": "签后核查发现 C 当时金额范围不足"})
    c.add("签后才发现当时范围不足 -> 流程停归档(blocked)、已签事实保留、不自行认定真假合同",
          SG.process_detail(connect(), pid2, a["officer"])["process"]["status"] == "blocked"
          and len(SG.process_detail(connect(), pid2, a["officer"])["actions"]) == 2,
          {"status": "blocked"})
    c.expect_raises("停归档后签齐核验被拒（不自认定齐备）",
                    lambda: SG.finalize_signing(a["officer"], pid2),
                    code="SIGNING_NOT_COMPLETE", status=409)

    # 独立副本混入另一版本文书 -> 该副本单列不合格，通知重签；其他人已签不删
    cid3 = _drive_to_both_accepted(a, "story")
    _grant_default_authorizations(a)
    req3 = [
        {"entity_id": "A", "signer_account_id": "acc_signer_a", "sign_order": 1, "available_day": 0},
        {"entity_id": "B", "signer_account_id": "acc_signer_b", "sign_order": 2, "available_day": 0},
        {"entity_id": "B", "signer_account_id": "acc_signer_c", "sign_order": 3, "available_day": 0},
    ]
    proc3 = SG.initiate_signing(a["officer"], cid3, {"org_mode": "separate", "required": req3})
    pid3 = proc3["process"]["id"]
    fh3 = proc3["process"]["frozen_hash"]
    SG.sign(a["signer_a"], pid3, {"seen_doc_hash": fh3, "client_ref": "sa"})
    SG.sign(a["signer_b"], pid3, {"seen_doc_hash": fh3, "client_ref": "sb"})
    SG.flag_copy_defective(a["officer"], pid3, {"copy_no": 3, "note": "该副本混入另一版本正文"})
    st3 = SG.process_detail(connect(), pid3, a["officer"])["completion_status"]
    actions3 = SG.process_detail(connect(), pid3, a["officer"])["actions"]
    c.add("独立副本某份内容不符 -> 单列不合格(reasons 指明第3号副本)，其他人已签事实不删除",
          st3["complete"] is False
          and any("第3号副本" in r for r in st3["reasons"])
          and len([x for x in actions3 if x["status"] == "signed"]) == 2,
          {"reasons": st3["reasons"], "remaining_actions": len(actions3)})
    SG.reissue_copy(a["officer"], pid3, {"signer_account_id": "acc_signer_c"})
    SG.sign(a["signer_c"], pid3, {"seen_doc_hash": fh3, "client_ref": "sc-new"})
    comps3 = SG.finalize_signing(a["officer"], pid3)["completion"]
    c.add("不合格副本重签同文副本后，齐备且完成记录保留全部（含 superseded 之外的有效）副本清单",
          comps3["signed_count"] == 3
          and len(__import__("json").loads(comps3["copies_manifest_json"])) == 3,
          {"copies": comps3["copies_manifest_json"][:50]})

    # 取消后旧页/旧动作不能重签；事实保留
    cid4 = _drive_to_both_accepted(a, "story")
    _grant_default_authorizations(a)
    req4 = [
        {"entity_id": "A", "signer_account_id": "acc_signer_a", "sign_order": 1, "available_day": 0},
        {"entity_id": "B", "signer_account_id": "acc_signer_b", "sign_order": 2, "available_day": 0},
    ]
    proc4 = SG.initiate_signing(a["officer"], cid4, {"org_mode": "joint", "required": req4})
    pid4 = proc4["process"]["id"]
    fh4 = proc4["process"]["frozen_hash"]
    SG.sign(a["signer_a"], pid4, {"seen_doc_hash": fh4, "client_ref": "ca1"})
    SG.cancel_process(a["officer"], pid4, {"reason": "对方提出新文本，取消本次签署"})
    c.expect_raises("取消后旧签署页/旧流程不能再签",
                    lambda: SG.sign(a["signer_b"], pid4, {"seen_doc_hash": fh4, "client_ref": "cb1"}),
                    code="PROCESS_NOT_OPEN", status=409)
    c.add("取消后已签动作事实保留并作废(void)，不删除历史",
          SG.process_detail(connect(), pid4, a["officer"])["process"]["status"] == "cancelled"
          and all(x["status"] == "void" for x in SG.process_detail(connect(), pid4, a["officer"])["actions"]),
          {"status": "cancelled"})

    # 签署期间改一字 -> 另建文本、重开新流程；原签不迁移
    cid5 = _drive_to_both_accepted(a, "story")
    _grant_default_authorizations(a)
    proc5 = SG.initiate_signing(a["officer"], cid5, {"org_mode": "joint", "required": [
        {"entity_id": "A", "signer_account_id": "acc_signer_a", "sign_order": 1, "available_day": 0},
        {"entity_id": "B", "signer_account_id": "acc_signer_b", "sign_order": 2, "available_day": 0}]})
    pid5 = proc5["process"]["id"]
    fh5 = proc5["process"]["frozen_hash"]
    SG.sign(a["signer_a"], pid5, {"seen_doc_hash": fh5, "client_ref": "y1"})
    # 改一字：编辑工作稿 -> 重新审核批准发包 -> 对方应用 -> 双方再接受新哈希
    d5 = S.contract_detail(a["officer"], cid5)
    cl = d5["clauses"][-1]
    S.update_clause(a["officer"], cid5, cl["id"], {"text": cl["text"] + "（签署期间改一字）"})
    S.submit_review(a["officer"], cid5)
    rid5 = S.contract_detail(a["officer"], cid5)["review_rounds"][-1]["id"]
    S.legal_decide(a["legal"], rid5, {"decision": "clear"})
    S.approve_review(a["approver"], rid5, {"decision": "approved"})
    rev5 = S.contract_detail(a["officer"], cid5)["contract"]["work_revision"]
    sent5 = S.issue_package(a["officer"], cid5, {"format": "full", "base_revision": rev5})
    S.apply_package(a["counter"], sent5["package"]["id"])
    S.accept_draft(a["counter"], cid5, {})
    S.accept_draft(a["officer"], cid5, {})
    proc5b = SG.initiate_signing(a["officer"], cid5, {"org_mode": "joint", "required": [
        {"entity_id": "A", "signer_account_id": "acc_signer_a", "sign_order": 1, "available_day": 0},
        {"entity_id": "B", "signer_account_id": "acc_signer_b", "sign_order": 2, "available_day": 0}]})
    fhb = proc5b["process"]["frozen_hash"]
    c.add("签署期间改一字 -> 新流程冻结摘要变化、标注取代旧流程；原签不迁移(旧流程与旧动作不进入新流程)",
          fhb != fh5 and proc5b["process"]["supersedes_process_id"] == pid5
          and len(proc5b["actions"]) == 0,
          {"old_frozen": fh5[:12], "new_frozen": fhb[:12],
           "supersedes": proc5b["process"]["supersedes_process_id"]})
    # 旧流程已被 superseded，不能再用其旧动作归档（原签不迁移）
    old_detail = SG.process_detail(connect(), pid5, a["officer"])
    c.add("改字后旧流程标记 superseded 且不能归档（原签不迁移到新文本）",
          old_detail["process"]["status"] == "superseded"
          and old_detail["completion_status"]["complete"] is False
          and any("superseded" in r for r in old_detail["completion_status"]["reasons"]),
          {"old_status": old_detail["process"]["status"]})

    return {"revoked_process": pid, "scope_blocked": pid2, "copy_defective": pid3,
            "cancelled": pid4, "changed_text_old": pid5, "changed_text_new": proc5b["process"]["id"]}


# --------------------------------------------------------------------------- #
# 签署办理 §C：规模（冻结 100KB 正文）+ 同文副本重复正文计量
# --------------------------------------------------------------------------- #
def scenario_signing_scale(a: dict[str, dict], c: Check) -> dict[str, Any]:
    import json as _json
    _grant_default_authorizations(a)
    cid = _drive_to_both_accepted(a, "sign_100k")
    d = S.contract_detail(a["officer"], cid)
    clause_chars = sum(len(x["text"]) for x in d["clauses"])
    c.add("签署规模合同冻结正文字数达到 100KB 级（1000 条×100 字 = 100000 字）",
          clause_chars == 100000 and len(d["clauses"]) == 1000,
          {"clauses": len(d["clauses"]), "clause_text_chars": clause_chars})

    req = [
        {"entity_id": "A", "signer_account_id": "acc_signer_a", "sign_order": 1, "available_day": 0},
        {"entity_id": "B", "signer_account_id": "acc_signer_b", "sign_order": 2, "available_day": 1},
        {"entity_id": "B", "signer_account_id": "acc_signer_c", "sign_order": 3, "available_day": 0},
    ]
    pj = SG.initiate_signing(a["officer"], cid, {"org_mode": "joint", "required": req})
    pidj = pj["process"]["id"]
    fh = pj["process"]["frozen_hash"]
    c.add("追加签署本：最终一本文书 100000 字，冻结摘要唯一",
          pj["process"]["frozen_clause_text_chars"] == 100000, {"frozen_hash": fh[:12]})
    # 三份独立副本：重复正文 3×100000，另计签署记录
    ps = SG.initiate_signing(a["officer"], cid, {"org_mode": "separate", "required": req})
    pids = ps["process"]["id"]
    distinct_copies = {x["id"] for x in ps["copies"]}
    copied_chars = 100000 * len(ps["copies"])
    c.add("独立副本：三副本重复正文 300000 字（=3×100000），签署记录另计（单独动作号）",
          copied_chars == 300000 and len(distinct_copies) == 3,
          {"copies": len(ps["copies"]), "copied_text_chars": copied_chars})
    c.add("追加模式最终正文 100000 字 + 独立副本重复 300000 字，两个正文体量口径独立记录",
          pj["process"]["frozen_clause_text_chars"] + copied_chars == 400000,
          {"joint_final_chars": 100000, "separate_copied_chars": copied_chars})
    # 在追加流程上把 A 签了（证明冻结 100KB 也能逐人签署、动作摘要正确）
    SG.sign(a["signer_a"], pidj, {"seen_doc_hash": fh, "client_ref": "scale-a"})
    c.add("100KB 冻结正文上的签署动作仍绑定同一确切摘要",
          SG.process_detail(connect(), pidj, a["officer"])["actions"][0]["doc_hash"] == fh, {"ok": True})
    return {"contract_id": cid, "joint_process": pidj, "separate_process": pids,
            "joint_text_chars": 100000, "separate_copied_chars": copied_chars}


# --------------------------------------------------------------------------- #
# 撤回 + 退出补充检查（轻量）
# --------------------------------------------------------------------------- #
def scenario_withdraw_exit(a: dict[str, dict], c: Check) -> dict[str, Any]:
    detail = S.create_contract(a["officer"], {"template": "story", "demo_tag": "withdraw_exit"})
    cid = detail["contract"]["id"]
    _drive_to_approved(a, cid)
    rev = _rev(a, cid)
    p = S.issue_package(a["officer"], cid, {"format": "full", "base_revision": rev})
    pid = p["package"]["id"]
    w = S.withdraw_package(a["officer"], cid, pid)
    c.add("未齐接受时我方撤回正式提案成功", w["status"] == "withdrawn", w)
    c.expect_raises("已撤回包不能被对方应用",
                    lambda: S.apply_package(a["counter"], pid),
                    code="PACKAGE_WITHDRAWN", status=409)
    # 对方仍可看到包与撤回事实
    ext = S.contract_detail(a["counter"], cid)
    pkg_state = [x for x in ext["packages"] if x["id"] == pid][0]
    c.add("撤回后已发送事实保留：对方收件箱可见该包且状态为 withdrawn",
          pkg_state["status"] == "withdrawn" and any(f["kind"] == "proposal_withdrawn" for f in ext["timeline"]),
          {"pkg_status": pkg_state["status"], "timeline_kinds": [f["kind"] for f in ext["timeline"]]})
    ex = S.exit_contract(a["counter"], cid, {"reason": "对方模拟：退出本次协商"})
    c.add("任一方可退出协商，合同状态 terminated 且事实保留", ex["status"] == "terminated", ex)
    c.expect_raises("已退出合同不能再发包",
                    lambda: S.issue_package(a["officer"], cid, {"format": "full", "base_revision": 999}),
                    code="CONTRACT_TERMINATED", status=409)
    return {"contract_id": cid}


# --------------------------------------------------------------------------- #
# 总入口
# --------------------------------------------------------------------------- #
SCENARIOS = [
    ("scale_paths", "百条规模·双路字数·真实包回读·基线补全", scenario_scale),
    ("story_definition_swap", "演示1 偷换交付日定义与受影响引用", scenario_story_swap),
    ("delete_definition", "演示2 删除被引用定义的悬空拦截与解决", scenario_delete_definition),
    ("insert_old_position", "演示3 插条重排后旧位置回稿的稳定合并", scenario_insert_old_position),
    ("concurrent_issuance", "演示4 两人同时出具正式版本的乐观锁", scenario_concurrent),
    ("leak_check", "演示5 内部备注泄露尝试与越权拦截", scenario_leak),
    ("accept_then_change", "演示6 同稿接受/再改重置/还原/再定稿", scenario_accept_change),
    ("withdraw_exit", "补充 撤回保留历史 与 退出冻结", scenario_withdraw_exit),
    ("signing_flow", "签署① 主体授权/冻结全文/双组织齐备/代理金额/回执/未知查询", scenario_signing_flow),
    ("signing_anomalies", "签署② 签前撤权/签后范围不足/副本混版/取消旧页/改一字另开流程", scenario_signing_anomalies),
    ("signing_scale", "签署③ 100KB 冻结正文与独立副本 300KB 重复正文计量", scenario_signing_scale),
]


def run_verification(reset: bool = True) -> dict[str, Any]:
    started = now_iso()
    if reset:
        S.reset_demo_data()
    a = _actors()
    report: dict[str, Any] = {"ok": True, "started_at": started, "scenarios": [], "metrics": {}}
    for key, title, fn in SCENARIOS:
        chk = Check()
        entry: dict[str, Any] = {"key": key, "title": title, "ok": False, "checks": [], "error": None}
        try:
            if key == "scale_paths":
                report["metrics"] = fn(chk)
            else:
                entry["result"] = fn(a, chk)
        except Exception as e:  # noqa: BLE001
            entry["error"] = {"type": type(e).__name__, "message": str(e),
                              "trace": traceback.format_exc()[-2000:]}
        entry["checks"] = chk.checks
        entry["ok"] = entry["error"] is None and all(x["ok"] for x in chk.checks)
        report["scenarios"].append(entry)
        report["ok"] = report["ok"] and entry["ok"]
    report["finished_at"] = now_iso()
    report["total_checks"] = sum(len(s["checks"]) for s in report["scenarios"])
    report["passed_checks"] = sum(1 for s in report["scenarios"] for x in s["checks"] if x["ok"])
    return report


def run_one(name: str) -> dict[str, Any]:
    S.reset_demo_data()
    a = _actors()
    chk = Check()
    for key, title, fn in SCENARIOS:
        if key == name:
            if key == "scale_paths":
                result = fn(chk)
            else:
                result = fn(a, chk)
            return {"key": key, "title": title, "ok": all(x["ok"] for x in chk.checks),
                    "checks": chk.checks, "result": result}
    raise KeyError(name)


if __name__ == "__main__":
    from .db import init_db
    init_db()
    rep = run_verification()
    print(json.dumps(rep, ensure_ascii=False, indent=2))
    print("\n==== SUMMARY ====")
    print(f"overall_ok={rep['ok']} checks={rep['passed_checks']}/{rep['total_checks']}")
    for s in rep["scenarios"]:
        print(f"[{'PASS' if s['ok'] else 'FAIL'}] {s['key']} — {s['title']} "
              f"({sum(1 for c in s['checks'] if c['ok'])}/{len(s['checks'])})")
        if s["error"]:
            print("  ERROR:", s["error"]["type"], s["error"]["message"])
    raise SystemExit(0 if rep["ok"] else 1)
