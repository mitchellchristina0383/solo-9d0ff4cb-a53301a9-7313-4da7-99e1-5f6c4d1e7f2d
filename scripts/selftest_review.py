#!/usr/bin/env python3
"""现场复盘页 · 网页/API 全链路自测：补录与撤掉冲突批次前后的判定。

两种运行方式：
  1) 进程内 Flask test client（默认隔离临时数据文件，无需端口）：
       python scripts/selftest_review.py --inproc
  2) 对已启动的服务做 HTTP 黑盒自测：
       REVIEW_DATA_FILE=/tmp/review-http.json python app.py &
       python scripts/selftest_review.py --base http://127.0.0.1:5000

核心叙事（与 tests/test_review.py 同一口径）：
  建单(10–20s) 无记录 → 待补查（两 AP 全窗缺记录）
  → 批次 B1：AP1 断连 10–14、AP2 断连 10–20 → 待补查（AP1 15–20 缺）
  → 补录 B2：AP1 断连 15–20 → 全程断连（相邻批次合并为 10–20）
  → 另一笔单含第 15s 确认连通 → 继续查发单
  → 录入冲突批 B3：AP1 连通 12–18（与 B1/B2 断连重叠）→ 待补查（矛盾 12–18，
    矛盾中的连通不算确认连通）
  → 撤掉 B3 → 恢复全程断连；[12,18] 重叠秒仍由 B1/B2 的记录判定
另覆盖：页面/静态资源契约、无状态判定预览、中文枚举兼容、400/404 契约、
示例种子幂等、整批列表与单笔查询、结束后清理自测数据。

退出码 0 表示全部断言通过。
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

MAIN_CODE = "SELFTEST-REVIEW-MAIN"
DISPATCH_CODE = "SELFTEST-REVIEW-DISPATCH"
CHECKS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    CHECKS.append((name, bool(ok), detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" —— {detail}" if detail else ""))


class HttpBrowser:
    def __init__(self, base: str):
        self.base = base.rstrip("/")

    def _raw(self, method: str, path: str, payload: dict | None = None) -> tuple[int, str]:
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        req = urllib.request.Request(
            f"{self.base}{path}", data=data,
            headers={"Content-Type": "application/json"}, method=method)
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return resp.status, resp.read().decode("utf-8")
        except urllib.error.HTTPError as exc:  # type: ignore[attr-defined]
            return exc.code, exc.read().decode("utf-8")

    def _request(self, method: str, path: str, payload: dict | None = None) -> tuple[int, dict]:
        status, body = self._raw(method, path, payload)
        try:
            return status, json.loads(body) if body else {}
        except json.JSONDecodeError:
            return status, {"ok": False, "error": body[:200]}

    def get(self, path: str) -> tuple[int, str]:
        return self._raw("GET", path)

    def get_json(self, path: str) -> tuple[int, dict]:
        return self._request("GET", path)

    def post_json(self, path: str, payload: dict | None = None) -> tuple[int, dict]:
        return self._request("POST", path, payload)

    def delete(self, path: str) -> tuple[int, dict]:
        return self._request("DELETE", path)


class InprocBrowser:
    def __init__(self):
        from app import create_app

        self.tmpdir = tempfile.TemporaryDirectory(prefix="review-selftest-")
        self.app = create_app(review_data_file=Path(self.tmpdir.name) / "review.json")
        self.client = self.app.test_client()

    def get(self, path: str) -> tuple[int, str]:
        resp = self.client.get(path)
        return resp.status_code, resp.get_data(as_text=True)

    def get_json(self, path: str) -> tuple[int, dict]:
        resp = self.client.get(path)
        return resp.status_code, resp.get_json()

    def post_json(self, path: str, payload: dict | None = None) -> tuple[int, dict]:
        resp = self.client.post(path, json=payload) if payload is not None else self.client.post(path)
        return resp.status_code, resp.get_json()

    def delete(self, path: str) -> tuple[int, dict]:
        resp = self.client.delete(path)
        return resp.status_code, resp.get_json()


def _case_payload(code: str) -> dict:
    return {"code": code, "scan_sec": 10, "deadline": 20, "gun": "自测盘点枪-G9"}


def _entry(ap: str, status: str, s: int, e: int) -> dict:
    return {"ap": ap, "status": status, "start": s, "end": e}


def run(browser) -> int:
    print("=" * 74)
    print("现场复盘页 · 自测（补录 + 撤掉冲突批次前后判定）")
    print("=" * 74)

    # 0. 页面与静态资源契约
    st, html = browser.get("/review")
    check("GET /review 返回 200", st == 200, f"status={st}")
    for marker in ['id="caseForm"', 'id="caseCode"', 'id="caseList"', 'id="batchForm"',
                   'id="batchEntryRows"', 'id="pendingBody"', 'id="evidenceBody"',
                   'id="apStrips"', 'id="secondBody"', 'id="seedBtn"',
                   "/api/review/cases", "/api/review/judge", "review.js"]:
        check(f"复盘页包含控件/接口标记 {marker!r}", marker in html)
    st, js = browser.get("/static/js/review.js")
    check("GET /static/js/review.js 200 且含提交/撤批/预览逻辑",
          st == 200 and "submitBatch" in js and "deleteBatch" in js
          and "/api/review/judge" in js and "collectDraftBatch" in js, f"{len(js)} chars")
    st, css = browser.get("/static/css/styles.css")
    check("样式表含复盘状态条/徽章样式", st == 200 and "strip-seg" in css and "vbadge-" in css)
    st, drill = browser.get("/")
    check("演练台首页仍可访问且有复盘页入口",
          st == 200 and "/review" in drill and "现场复盘" in drill)

    # 清理可能残留的自测单（HTTP 模式下重复运行）
    st, listing = browser.get_json("/api/review/cases")
    for c in listing.get("cases", []):
        if c["code"] in (MAIN_CODE, DISPATCH_CODE):
            browser.delete(f"/api/review/cases/{c['id']}")

    main_id = None
    try:
        # 1. 建单（无批次）→ 待补查，两 AP 全窗缺记录
        st, data = browser.post_json("/api/review/cases", _case_payload(MAIN_CODE))
        check("POST /api/review/cases 建单 200", st == 200 and data.get("ok") is True,
              data.get("error", ""))
        main_id = data["case"]["id"]
        j0 = data["case"]["judgment"]
        check("无批次：判定 pending（待补查）", j0["verdict"] == "pending", j0["verdict"])
        check("无批次：两 AP 均列出 10–20s 缺记录",
              {(p["ap"], p["reason"], p["start"], p["end"]) for p in j0["pending"]}
              == {("ap1", "missing", 10, 20), ("ap2", "missing", 10, 20)},
              str([(p["ap"], p["reason"], p["start"], p["end"]) for p in j0["pending"]]))

        st, detail = browser.get_json(f"/api/review/cases/{main_id}")
        check("GET 单笔详情 200 且编号一致",
              st == 200 and detail["case"]["code"] == MAIN_CODE)

        # 2. B1 基线批：AP1 仅 10–14，AP2 全段断连
        st, data = browser.post_json(f"/api/review/cases/{main_id}/batches", {
            "label": "自测-B1-基线",
            "entries": [_entry("ap1", "disconnected", 10, 14),
                        _entry("ap2", "disconnected", 10, 20)]})
        check("补录 B1 返回 200", st == 200 and data.get("ok"), data.get("error", ""))
        j1 = data["case"]["judgment"]
        check("B1 后仍为待补查", j1["verdict"] == "pending", j1["verdict_label"])
        check("B1 后仅 AP1 15–20s 缺记录",
              [(p["ap"], p["reason"], p["start"], p["end"]) for p in j1["pending"]]
              == [("ap1", "missing", 15, 20)],
              str([(p["ap"], p["reason"], p["start"], p["end"]) for p in j1["pending"]]))
        b1_id = data["case"]["batches"][0]["id"]

        # 3. B2 补录 AP1 15–20 → 全程断连
        st, data = browser.post_json(f"/api/review/cases/{main_id}/batches", {
            "label": "自测-B2-补录",
            "entries": [_entry("ap1", "disconnected", 15, 20)]})
        check("补录 B2 返回 200", st == 200 and data.get("ok"), data.get("error", ""))
        j2 = data["case"]["judgment"]
        check("B2 补录后判定全程断连", j2["verdict"] == "full_disconnect"
              and j2["verdict_label"] == "全程断连", j2["verdict_label"])
        check("全程断连：无待补查、无连通证据、joint 11 秒双断",
              j2["pending"] == [] and j2["connected_evidence"] == []
              and j2["joint_counts"]["both_disconnected"] == 11,
              str(j2["joint_counts"]))
        ap1_seg = j2["aps"]["ap1"]["segments"]
        check("跨批次相邻段合并为 AP1 10–20s 一致断连",
              ap1_seg == [{"start": 10, "end": 20, "state": "disconnected",
                           "reason": "confirmed", "seconds": 11}], str(ap1_seg))
        b2_id = data["case"]["batches"][1]["id"]

        # 4. 另一笔单：任一 AP 一秒确认连通 → 继续查发单
        st, data = browser.post_json("/api/review/cases", _case_payload(DISPATCH_CODE))
        check("建发单排查单 200", st == 200 and data.get("ok"), data.get("error", ""))
        d_id = data["case"]["id"]
        st, data = browser.post_json(f"/api/review/cases/{d_id}/batches", {
            "label": "自测-含连通秒",
            "entries": [_entry("ap1", "disconnected", 10, 20),
                       _entry("ap2", "disconnected", 10, 14),
                       _entry("ap2", "connected", 15, 15),
                       _entry("ap2", "disconnected", 16, 20)]})
        jd = data["case"]["judgment"]
        check("AP2 第 15s 确认连通 → 继续查发单",
              jd["verdict"] == "check_dispatch" and jd["verdict_label"] == "继续查发单",
              jd["verdict_label"])
        check("连通证据精确为 AP2 15–15s（1 秒，含端点）",
              [(e["ap"], e["start"], e["end"], e["seconds"]) for e in jd["connected_evidence"]]
              == [("ap2", 15, 15, 1)], str(jd["connected_evidence"]))

        # 5. 给主单录入冲突/误录批 B3：AP1 连通 12–18，与 B1/B2 断连重叠
        st, data = browser.post_json(f"/api/review/cases/{main_id}/batches", {
            "label": "自测-B3-误录冲突",
            "entries": [_entry("ap1", "connected", 12, 18)]})
        check("录入冲突批 B3 返回 200", st == 200 and data.get("ok"), data.get("error", ""))
        j3 = data["case"]["judgment"]
        b3_id = data["case"]["batches"][2]["id"]
        check("冲突批存在时判定回到待补查", j3["verdict"] == "pending", j3["verdict_label"])
        check("矛盾段精确为 AP1 12–18s（7 秒）",
              [(p["ap"], p["reason"], p["start"], p["end"], p["seconds"])
               for p in j3["pending"]] == [("ap1", "conflict", 12, 18, 7)],
              str([(p["ap"], p["reason"], p["start"], p["end"]) for p in j3["pending"]]))
        check("矛盾秒中的连通记录不算确认连通（证据为空）",
              j3["connected_evidence"] == [], str(j3["connected_evidence"]))
        row12 = next(r for r in j3["grid"] if r["t"] == 12)
        row10 = next(r for r in j3["grid"] if r["t"] == 10)
        check("逐秒网格：t=12 AP1 矛盾未知；t=10 AP1 仍确认断连",
              row12["ap1"] == "unknown" and row12["ap1_reason"] == "conflict"
              and row10["ap1"] == "disconnected",
              f"t12={row12['ap1']}/{row12['ap1_reason']} t10={row10['ap1']}")

        # 6. 无状态判定预览（含中文枚举/别名兼容）
        st, data = browser.post_json("/api/review/judge", {
            "code": "PREVIEW", "scan_sec": 0, "deadline": 2,
            "batches": [{"entries": [
                {"ap": "AP1", "state": "断连", "start": "0", "end": 2},
                {"ap": "AP-B", "state": "断开", "start": 0, "end": 2}]}]})
        check("POST /api/review/judge 中文枚举/字符串秒兼容 → 全程断连",
              st == 200 and data["judgment"]["verdict"] == "full_disconnect",
              data.get("error", ""))
        st, data = browser.post_json("/api/review/judge", {
            "case": {"code": "PV", "scan_sec": 5, "deadline": 6},
            "batches": [{"entries": [
                {"ap": "ap1", "status": "disconnected", "start": 5, "end": 6},
                {"ap": "ap2", "status": "connected", "start": 6, "end": 6}]}]})
        check("预览：AP2 第 6s 连通 → 继续查发单（闭区间端点生效）",
              st == 200 and data["judgment"]["verdict"] == "check_dispatch")

        # 7. 撤掉冲突批 B3 —— 任务要求的关键前后对照
        st, data = browser.delete(f"/api/review/cases/{main_id}/batches/{b3_id}")
        check("DELETE 冲突批返回 200", st == 200 and data.get("ok"), data.get("error", ""))
        j4 = data["case"]["judgment"]
        remaining = [b["id"] for b in data["case"]["batches"]]
        check("撤批后批次只剩 B1、B2", remaining == [b1_id, b2_id], str(remaining))
        check("撤掉冲突批后判定恢复全程断连", j4["verdict"] == "full_disconnect"
              and j4["verdict_label"] == "全程断连", j4["verdict_label"])
        check("撤批后待补查清空", j4["pending"] == [])
        seg = j4["aps"]["ap1"]["segments"][0]
        check("重叠时段仍按其他批次判断：AP1 10–20 由 B1(10–14)+B2(15–20) 断连拼成",
              (seg["start"], seg["end"], seg["state"], seg["seconds"]) == (10, 20, "disconnected", 11),
              str(seg))

        # 8. 整批列表 / 单笔查询 / 统计
        st, listing = browser.get_json("/api/review/cases")
        codes = {c["code"]: c for c in listing.get("cases", [])}
        check("整批列表含两笔自测单且摘要判定正确",
              MAIN_CODE in codes and DISPATCH_CODE in codes
              and codes[MAIN_CODE]["verdict"] == "full_disconnect"
              and codes[DISPATCH_CODE]["verdict"] == "check_dispatch",
              str({k: v["verdict"] for k, v in codes.items() if k.startswith("SELFTEST")}))
        check("列表 summary 计数自洽",
              listing["summary"]["total"] >= 2
              and listing["summary"]["full_disconnect"] >= 1
              and listing["summary"]["check_dispatch"] >= 1,
              str(listing.get("summary")))
        st, detail = browser.get_json(f"/api/review/cases/{main_id}")
        check("撤批后 GET 单笔详情与响应一致（持久化/多 worker 口径）",
              st == 200 and detail["case"]["judgment"]["verdict"] == "full_disconnect")

        # 9. 错误契约
        st, bad = browser.post_json("/api/review/cases",
                                    {"code": "BAD", "scan_sec": 20, "deadline": 10})
        check("扫码晚于期限 → 400", st == 400 and bad.get("ok") is False)
        st, bad = browser.post_json(f"/api/review/cases/{main_id}/batches",
                                   {"entries": [{"ap": "ap9", "status": "connected",
                                                  "start": 1, "end": 2}]})
        check("未知 AP → 400", st == 400 and "AP" in bad.get("error", ""))
        st, bad = browser.post_json(f"/api/review/cases/{main_id}/batches",
                                   {"entries": [{"ap": "ap1", "status": "connected",
                                                 "start": 9, "end": 2}]})
        check("开始晚于结束 → 400", st == 400)
        st, bad = browser.delete(f"/api/review/cases/{main_id}/batches/{b3_id}")
        check("重复撤掉已删除批次 → 404", st == 404 and bad.get("ok") is False)
        st, bad = browser.get_json("/api/review/cases/c_ghost")
        check("查询不存在复盘单 → 404", st == 404)

        # 10. 示例种子：三种结论齐全且幂等
        st, seed = browser.post_json("/api/review/seed")
        check("POST /api/review/seed 200", st == 200 and seed.get("ok"), seed.get("error", ""))
        seed_verdicts = {c["code"]: c["judgment"]["verdict"] for c in seed.get("cases", [])}
        check("示例三套分别为 全程断连/继续查发单/待补查",
              seed_verdicts.get("SCAN-DEMO-01") == "full_disconnect"
              and seed_verdicts.get("SCAN-DEMO-02") == "check_dispatch"
              and seed_verdicts.get("SCAN-DEMO-03") == "pending",
              str(seed_verdicts))
        st, seed2 = browser.post_json("/api/review/seed")
        check("种子重复调用幂等（仍为 3 套示例）",
              st == 200 and len(seed2.get("cases", [])) == 3)

        # 11. 删除发单排查单（整单删除路径）
        st, _ = browser.delete(f"/api/review/cases/{d_id}")
        check("DELETE 发单排查单 200", st == 200)

    finally:
        # 兜底清理：删除所有自测编号的复盘单（HTTP 共享服务时不留垃圾）
        try:
            _st, listing = browser.get_json("/api/review/cases")
            for c in listing.get("cases", []):
                if c["code"] in (MAIN_CODE, DISPATCH_CODE):
                    browser.delete(f"/api/review/cases/{c['id']}")
            _st, listing = browser.get_json("/api/review/cases")
            leftover = [c["code"] for c in listing.get("cases", [])
                        if c["code"] in (MAIN_CODE, DISPATCH_CODE)]
            check("自测数据已清理（无残留 SELFTEST-REVIEW 单）", leftover == [], str(leftover))
        except Exception as exc:  # noqa: BLE001 - 清理失败不应掩盖主流程结果
            check("自测数据清理执行成功", False, repr(exc))

    return _summary()


def _summary() -> int:
    total = len(CHECKS)
    passed = sum(1 for _, ok, _ in CHECKS if ok)
    print("=" * 74)
    print(f"复盘页自测结果：{passed}/{total} 项通过")
    if passed != total:
        print("失败项：")
        for name, ok, detail in CHECKS:
            if not ok:
                print(f"  - {name} {detail}")
        return 1
    print("全部通过 ✅")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://127.0.0.1:5000")
    parser.add_argument("--inproc", action="store_true", help="使用 Flask test client 进程内自测")
    args = parser.parse_args()
    browser = InprocBrowser() if args.inproc else HttpBrowser(args.base)
    try:
        return run(browser)
    except urllib.error.URLError as exc:  # type: ignore[attr-defined]
        print(f"无法连接 {args.base}：{exc}\n"
              "请先启动服务：REVIEW_DATA_FILE=/tmp/review-http.json /tmp/venv/bin/python app.py "
              "或 docker compose up --build")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
