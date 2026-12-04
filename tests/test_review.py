"""现场复盘页：判定引擎语义 + Review API 全流程测试。

覆盖任务口径：闭区间含两端、缺记录/矛盾秒视为未知、全程断连、任一确认连通
转查发单、待补查时段、分批补录与撤掉冲突批次后按剩余批次重算（重叠仍由其他
批次判断）、存储多 worker 安全的基本契约与输入校验。
"""
from __future__ import annotations

import json

import pytest

import reviewengine as R
from app import create_app


# ---------------------------------------------------------------------------
# 构造辅助
# ---------------------------------------------------------------------------

def case(code="T-001", scan=10, deadline=20):
    return {"code": code, "scan_sec": scan, "deadline": deadline,
            "gun": "G7", "note": "", "ap_names": dict(R.AP_NAMES)}


def batch(entries, label="批次", bid=None):
    b = {"label": label, "entries": entries}
    if bid:
        b["id"] = bid
    return b


def disc(ap, s, e):
    return {"ap": ap, "status": R.DISCONNECTED, "start": s, "end": e}


def conn(ap, s, e):
    return {"ap": ap, "status": R.CONNECTED, "start": s, "end": e}


WINDOW = (10, 20)


# ---------------------------------------------------------------------------
# 引擎：核心判定
# ---------------------------------------------------------------------------

def test_empty_batches_is_pending_with_both_aps_missing_full_window():
    j = R.judge(case(), [])
    assert j["verdict"] == R.VERDICT_PENDING
    assert j["verdict_label"] == "待补查"
    assert j["window"] == list(WINDOW) and j["window_seconds"] == 11
    assert {(p["ap"], p["reason"], p["start"], p["end"]) for p in j["pending"]} == {
        (R.AP1, R.REASON_MISSING, 10, 20),
        (R.AP2, R.REASON_MISSING, 10, 20),
    }
    assert j["joint_counts"] == {"both_disconnected": 0, "any_connected": 0, "undetermined": 11}


def test_both_aps_disconnected_every_second_is_full():
    j = R.judge(case(), [batch([disc("ap1", 10, 20), disc("ap2", 10, 20)])])
    assert j["verdict"] == R.VERDICT_FULL
    assert j["verdict_label"] == "全程断连"
    assert j["pending"] == [] and j["connected_evidence"] == []
    assert j["joint_counts"]["both_disconnected"] == 11
    for ap in R.APS:
        cov = j["aps"][ap]["coverage"]
        assert cov[R.DISCONNECTED] == 11
        assert cov[f"{R.ST_UNKNOWN}_{R.REASON_MISSING}"] == 0


def test_inclusive_endpoints_single_second_interval():
    # [15,15] 只覆盖第 15 秒；[10,20] 覆盖 11 秒
    j = R.judge(case(), [batch([disc("ap1", 15, 15), disc("ap2", 10, 20)])])
    ap1_segs = j["aps"]["ap1"]["segments"]
    assert [(s["start"], s["end"], s["state"]) for s in ap1_segs] == [
        (10, 14, R.ST_UNKNOWN), (15, 15, R.ST_DISCONNECTED), (16, 20, R.ST_UNKNOWN)]
    assert j["pending"] and all(p["reason"] == R.REASON_MISSING for p in j["pending"])


def test_missing_tail_listed_as_pending_interval():
    j = R.judge(case(), [batch([disc("ap1", 10, 14), disc("ap2", 10, 20)])])
    assert j["verdict"] == R.VERDICT_PENDING
    assert [(p["ap"], p["reason"], p["start"], p["end"], p["seconds"]) for p in j["pending"]] == [
        (R.AP1, R.REASON_MISSING, 15, 20, 6)]


def test_one_confirmed_connected_second_means_check_dispatch():
    j = R.judge(case(), [batch([
        disc("ap1", 10, 20),
        disc("ap2", 10, 14), conn("ap2", 15, 15), disc("ap2", 16, 20),
    ])])
    assert j["verdict"] == R.VERDICT_DISPATCH
    assert j["verdict_label"] == "继续查发单"
    assert [(e["ap"], e["start"], e["end"], e["seconds"]) for e in j["connected_evidence"]] == [
        ("ap2", 15, 15, 1)]
    # 结论提示文案包含“继续排查发单”
    assert "发单" in j["summary"]


def test_conflicting_records_become_unknown_not_connected():
    # 连通记录被断连记录在同一秒覆盖 → 矛盾未知，不能触发“继续查发单”
    j = R.judge(case(), [batch([disc("ap1", 10, 20), conn("ap1", 12, 18)])])
    assert j["verdict"] == R.VERDICT_PENDING
    conflict = [p for p in j["pending"] if p["reason"] == R.REASON_CONFLICT]
    assert [(p["ap"], p["start"], p["end"], p["seconds"]) for p in conflict] == [
        ("ap1", 12, 18, 7)]
    assert j["connected_evidence"] == []
    grid_12 = next(r for r in j["grid"] if r["t"] == 12)
    assert grid_12["ap1"] == R.ST_UNKNOWN and grid_12["ap1_reason"] == R.REASON_CONFLICT


def test_cross_batch_consensus_and_merging():
    # 两个批次分别覆盖相邻段，状态一致 → 合并为整条全程断连
    j = R.judge(case(), [
        batch([disc("ap1", 10, 14), disc("ap2", 10, 20)], "B1", "b1"),
        batch([disc("ap1", 15, 20)], "B2", "b2"),
    ])
    assert j["verdict"] == R.VERDICT_FULL
    assert j["aps"]["ap1"]["segments"] == [
        {"start": 10, "end": 20, "state": R.ST_DISCONNECTED,
         "reason": R.REASON_CONFIRMED, "seconds": 11}]
    assert set(j["batch_ids"]) == {"b1", "b2"}


def test_remove_conflict_batch_restores_full_and_others_judge_overlap():
    """任务要求的核心叙事：补录 → 全程断连；加入冲突误录批 → 待补查；
    撤掉冲突批 → 恢复全程断连；重叠秒仍由其余批次判断。"""
    b1 = batch([disc("ap1", 10, 14), disc("ap2", 10, 20)], "基线批", "b1")
    b2 = batch([disc("ap1", 15, 20)], "补录批", "b2")
    b3 = batch([conn("ap1", 12, 18)], "误录冲突批", "b3")

    assert R.judge(case(), [b1])["verdict"] == R.VERDICT_PENDING
    assert R.judge(case(), [b1, b2])["verdict"] == R.VERDICT_FULL

    conflicted = R.judge(case(), [b1, b2, b3])
    assert conflicted["verdict"] == R.VERDICT_PENDING
    assert [(p["reason"], p["start"], p["end"]) for p in conflicted["pending"]
            if p["ap"] == "ap1"] == [(R.REASON_CONFLICT, 12, 18)]

    # 撤掉 b3（等价于只剩剩余批次）
    restored = R.judge(case(), [b1, b2])
    assert restored["verdict"] == R.VERDICT_FULL
    assert restored["pending"] == []
    seg = restored["aps"]["ap1"]["segments"][0]
    assert (seg["start"], seg["end"], seg["state"]) == (10, 20, R.ST_DISCONNECTED)
    # b3 的冲突区间 [12,18] 分别与 b1 的 [12,14]、b2 的 [15,18] 重叠，
    # 撤掉后这些秒确实仍由 b1/b2 的断连记录判定（上面的合并段即证据）


def test_overlap_from_other_batch_survives_deletion_via_store(tmp_path):
    """存储层端到端：删除一个批次后，与其重叠的覆盖仍来自其他批次。"""
    store = R.ReviewStore(tmp_path / "review.json")
    c = store.create_case(case("STORE-1"))
    c, b1 = store.add_batch(c["id"], R.normalize_batch(batch(
        [disc("ap1", 10, 20), disc("ap2", 10, 20)])))
    c, b_bad = store.add_batch(c["id"], R.normalize_batch(batch(
        [conn("ap1", 10, 20)], "冲突批")))
    assert R.serialize_case(c)["judgment"]["verdict"] == R.VERDICT_PENDING

    c2 = store.delete_batch(c["id"], b_bad["id"])
    j = R.serialize_case(c2)["judgment"]
    assert j["verdict"] == R.VERDICT_FULL
    assert [b["id"] for b in c2["batches"]] == [b1["id"]]
    # 再读一次（模拟另一个 worker / 新请求），结果一致
    reloaded = store.get_case(c["id"])
    assert R.serialize_case(reloaded)["judgment"]["verdict"] == R.VERDICT_FULL


def test_demo_seed_covers_three_verdicts_and_idempotent(tmp_path):
    store = R.ReviewStore(tmp_path / "review.json")
    first = store.seed_demo()
    verdicts = {R.serialize_case(c)["judgment"]["verdict"] for c in first}
    assert verdicts == {R.VERDICT_FULL, R.VERDICT_DISPATCH, R.VERDICT_PENDING}
    second = store.seed_demo()
    assert len(second) == 3
    assert len(store.list_cases()) == 3  # 幂等，不重复造


# ---------------------------------------------------------------------------
# 归一化 / 校验
# ---------------------------------------------------------------------------

def test_alias_tolerant_normalization():
    e = R.normalize_entry({"ap": "AP-B", "state": "断连", "start": "10", "end": 20}, 0)
    assert e == {"ap": "ap2", "status": "disconnected", "start": 10, "end": 20}
    e2 = R.normalize_entry({"ap": "AP-A", "connected": True, "start": 0, "end": 5}, 1)
    assert e2["ap"] == "ap1" and e2["status"] == R.CONNECTED


@pytest.mark.parametrize("payload,msg", [
    ({"code": "", "scan_sec": 1, "deadline": 2}, "扫码编号"),
    ({"code": "X", "scan_sec": 20, "deadline": 10}, "晚于期限"),
    ({"code": "X", "scan_sec": -1, "deadline": 10}, "0..86400"),
    ({"code": "X", "scan_sec": "abc", "deadline": 10}, "整数秒"),
    ({"code": "X", "scan_sec": 1, "deadline": 86401}, "0..86400"),
])
def test_case_validation_errors(payload, msg):
    with pytest.raises(R.ReviewError) as ei:
        R.normalize_case(payload)
    assert msg in str(ei.value)


@pytest.mark.parametrize("entry,msg", [
    ({"ap": "ap3", "status": "connected", "start": 1, "end": 2}, "AP"),
    ({"ap": "ap1", "status": "maybe", "start": 1, "end": 2}, "连通状态"),
    ({"ap": "ap1", "status": "connected", "start": 9, "end": 2}, "开始秒"),
    ({"ap": "ap1", "status": "connected", "start": True, "end": 2}, "布尔"),
])
def test_entry_validation_errors(entry, msg):
    with pytest.raises(R.ReviewError) as ei:
        R.normalize_entry(entry, 0)
    assert msg in str(ei.value)


def test_batch_requires_nonempty_entries_and_limit():
    with pytest.raises(R.ReviewError):
        R.normalize_batch({"label": "空批", "entries": []})
    with pytest.raises(R.ReviewError):
        R.normalize_batch({"entries": "not-a-list"})
    big = {"entries": [disc("ap1", 0, 1) for _ in range(R.MAX_ENTRIES_PER_BATCH + 1)]}
    with pytest.raises(R.ReviewError, match="最多"):
        R.normalize_batch(big)


def test_duplicate_code_rejected(tmp_path):
    store = R.ReviewStore(tmp_path / "r.json")
    store.create_case(case("DUP"))
    with pytest.raises(R.ReviewError, match="已存在"):
        store.create_case(case("DUP"))


def test_delete_missing_batch_raises_404(tmp_path):
    store = R.ReviewStore(tmp_path / "r.json")
    c = store.create_case(case("X"))
    with pytest.raises(R.ReviewNotFound):
        store.delete_batch(c["id"], "b_ghost")
    with pytest.raises(R.ReviewNotFound):
        store.add_batch("c_ghost", R.normalize_batch(batch([disc("ap1", 0, 1)])))


# ---------------------------------------------------------------------------
# HTTP API（Flask test client + 临时存储）
# ---------------------------------------------------------------------------

@pytest.fixture()
def client(tmp_path):
    app = create_app(review_data_file=tmp_path / "review_api.json")
    app.testing = True
    with app.test_client() as c:
        yield c


def test_review_page_and_assets(client):
    resp = client.get("/review")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "现场复盘" in html and 'id="caseForm"' in html and 'id="batchEntryRows"' in html
    assert "/api/review/cases" in html and "review.js" in html
    js = client.get("/static/js/review.js")
    css = client.get("/static/css/styles.css")
    assert js.status_code == 200 and b"deleteBatch" in js.data
    assert css.status_code == 200 and b"strip-seg" in css.data


def test_review_api_full_supplement_and_conflict_removal_flow(client):
    # 1. 新建复盘单（无批次）→ 待补查
    r = client.post("/api/review/cases", json={
        "code": "API-001", "scan_sec": 10, "deadline": 20, "gun": "G-07"})
    assert r.status_code == 200, r.get_data(as_text=True)
    cid = r.get_json()["case"]["id"]
    detail = r.get_json()["case"]
    assert detail["judgment"]["verdict"] == "pending"
    assert len(detail["judgment"]["pending"]) == 2

    # 2. 第一批：AP1 仅 10–14，AP2 全段断连 → 仍待补查（AP1 15–20 缺）
    r = client.post(f"/api/review/cases/{cid}/batches", json={"label": "B1", "entries": [
        {"ap": "ap1", "status": "disconnected", "start": 10, "end": 14},
        {"ap": "ap2", "status": "disconnected", "start": 10, "end": 20}]})
    assert r.status_code == 200
    j = r.get_json()["case"]["judgment"]
    assert j["verdict"] == "pending"
    assert [(p["ap"], p["start"], p["end"]) for p in j["pending"]] == [("ap1", 15, 20)]

    # 3. 补录第二批 AP1 15–20 → 全程断连
    r = client.post(f"/api/review/cases/{cid}/batches", json={"label": "B2 补录", "entries": [
        {"ap": "ap1", "status": "disconnected", "start": 15, "end": 20}]})
    assert r.status_code == 200
    detail = r.get_json()["case"]
    assert detail["judgment"]["verdict"] == "full_disconnect"
    b1 = detail["batches"][0]["id"]
    b2 = detail["batches"][1]["id"]

    # 4. 录入冲突/误录批 B3：AP1 连通 12–18（与 B1/B2 重叠）→ 待补查矛盾段
    r = client.post(f"/api/review/cases/{cid}/batches", json={"label": "B3 误录", "entries": [
        {"ap": "ap1", "status": "connected", "start": 12, "end": 18}]})
    assert r.status_code == 200
    detail = r.get_json()["case"]
    assert detail["judgment"]["verdict"] == "pending"
    assert [(p["reason"], p["start"], p["end"]) for p in detail["judgment"]["pending"]] == [
        ("conflict", 12, 18)]
    b3 = detail["batches"][2]["id"]

    # 5. 撤掉冲突批 → 回到全程断连；B1/B2 的重叠判定仍在
    r = client.delete(f"/api/review/cases/{cid}/batches/{b3}")
    assert r.status_code == 200
    detail = r.get_json()["case"]
    assert [b["id"] for b in detail["batches"]] == [b1, b2]
    assert detail["judgment"]["verdict"] == "full_disconnect"
    assert detail["judgment"]["pending"] == []

    # 6. 单笔查询与整批列表
    r = client.get(f"/api/review/cases/{cid}")
    assert r.status_code == 200 and r.get_json()["case"]["code"] == "API-001"
    r = client.get("/api/review/cases")
    data = r.get_json()
    assert data["ok"] and data["summary"]["total"] == 1
    assert data["cases"][0]["verdict"] == "full_disconnect"
    assert data["summary"]["full_disconnect"] == 1

    # 7. 撤掉不存在的批次 → 404；删除整单
    assert client.delete(f"/api/review/cases/{cid}/batches/{b3}").status_code == 404
    assert client.delete(f"/api/review/cases/{cid}").status_code == 200
    assert client.get(f"/api/review/cases/{cid}").status_code == 404
    assert client.delete(f"/api/review/cases/{cid}").status_code == 404


def test_api_check_dispatch_path_and_stateless_judge(client):
    # 无状态预览：任一 AP 一秒确认连通
    r = client.post("/api/review/judge", json={
        "case": {"code": "P", "scan_sec": 0, "deadline": 5},
        "batches": [{"entries": [
            {"ap": "ap1", "status": "disconnected", "start": 0, "end": 5},
            {"ap": "ap2", "status": "disconnected", "start": 0, "end": 2},
            {"ap": "ap2", "status": "connected", "start": 3, "end": 3},
            {"ap": "ap2", "status": "disconnected", "start": 4, "end": 5}]}]})
    assert r.status_code == 200
    j = r.get_json()["judgment"]
    assert j["verdict"] == "check_dispatch"
    assert j["connected_evidence"][0]["start"] == 3

    # 扁平字段 + 中文枚举也能判定
    r2 = client.post("/api/review/judge", json={
        "code": "P2", "scan_sec": 0, "deadline": 2,
        "batches": [{"entries": [
            {"ap": "AP1", "state": "断连", "start": 0, "end": 2},
            {"ap": "AP2", "state": "断连", "start": 0, "end": 2}]}]})
    assert r2.status_code == 200
    assert r2.get_json()["judgment"]["verdict"] == "full_disconnect"


def test_api_validation_errors_are_400(client):
    r = client.post("/api/review/cases", json={"code": "X", "scan_sec": 5, "deadline": 2})
    assert r.status_code == 400 and r.get_json()["ok"] is False
    r = client.post("/api/review/cases", json={"code": "X", "scan_sec": 1, "deadline": 9})
    cid = r.get_json()["case"]["id"]
    bad = client.post(f"/api/review/cases/{cid}/batches",
                       json={"entries": [{"ap": "ap9", "status": "connected", "start": 0, "end": 1}]})
    assert bad.status_code == 400 and "AP" in bad.get_json()["error"]
    missing = client.post("/api/review/cases/c_ghost/batches",
                          json={"entries": [{"ap": "ap1", "status": "connected", "start": 0, "end": 1}]})
    assert missing.status_code == 404


def test_api_seed_endpoint(client):
    r = client.post("/api/review/seed")
    assert r.status_code == 200
    codes = {c["code"] for c in r.get_json()["cases"]}
    assert codes == {"SCAN-DEMO-01", "SCAN-DEMO-02", "SCAN-DEMO-03"}
    r2 = client.post("/api/review/seed")
    assert r2.status_code == 200
    assert client.get("/api/review/cases").get_json()["summary"]["total"] == 3
