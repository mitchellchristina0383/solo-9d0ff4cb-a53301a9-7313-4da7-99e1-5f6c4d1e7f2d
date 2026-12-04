"""现场复盘引擎：逾期扫码单 + 两个 AP 对同一盘点枪的分批连通/断连日志。

任务口径（与复盘页、HTTP API、自测脚本保持一致）
------------------------------------------------
* 值班员先录入一笔已逾期扫码：扫码编号 ``code``、扫码秒 ``scan_sec``、期限
  ``deadline``；时间一律使用**已对齐的班次整数秒**，判定窗口为闭区间
  ``[scan_sec, deadline]``（区间含两端，共 ``deadline - scan_sec + 1`` 秒）。
* 随后可分多个批次录入两个 AP（``ap1`` / ``ap2``）对同一把盘点枪的
  连通（``connected``）或断连（``disconnected``）时段；每条时段也是闭区间
  整数秒 ``[start, end]``。一个批次就是一次误录可整体撤掉的日志组。
* 对同一个 AP、窗口内的每一秒，汇总**当前剩余全部批次**的记录：
  - 恰好有记录覆盖且状态一致 → 确认 ``connected`` / ``disconnected``；
  - 没有任何记录覆盖 → ``unknown / missing``（缺记录）；
  - 多条记录覆盖且状态不一致 → ``unknown / conflict``（记录相互矛盾）。
  矛盾秒按未知处理，即使其中夹着“连通”记录也不算确认连通。
* 判定优先级：
  1. 窗口内每一秒、两个 AP 都能**确认断连** → ``full_disconnect``（全程断连）；
  2. 否则任一 AP 有任意一秒**确认连通** → ``check_dispatch``（继续查发单）；
  3. 其余 → ``pending``（待补查），并列出每个 AP 的未知时段
     （区分缺记录 / 矛盾，相邻同因秒合并为区间）。
* 撤掉一个批次后，存储中该批次消失，判定按剩余批次重算；跨批次的重叠时段
  仍由其他批次的记录按同一规则判断（本模块的 :func:`judge` 只依赖传入批次，
  天然满足这一语义）。

存储 :class:`ReviewStore` 为 JSON 文件 + ``fcntl`` 跨进程文件锁 + 进程内
线程锁 + 原子替换，保证 gunicorn 多 worker 下读写一致；路径可用
``REVIEW_DATA_FILE`` 环境变量或构造参数覆盖。
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import secrets
import threading
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator

ROOT = Path(__file__).resolve().parent
DEFAULT_STORE_PATH = ROOT / "data" / "review_store.json"

#: 两个受盯防的接入点（与演练台 simengine 的 ap1/ap2 约定一致）
AP1 = "ap1"
AP2 = "ap2"
APS: tuple[str, str] = (AP1, AP2)
AP_NAMES: dict[str, str] = {
    AP1: "AP-A（接入点一）",
    AP2: "AP-B（接入点二）",
}

CONNECTED = "connected"
DISCONNECTED = "disconnected"
STATUSES: tuple[str, str] = (CONNECTED, DISCONNECTED)

#: 班次秒上限：24 小时对齐秒，足够覆盖一个班次，又能挡住异常天文数字
MAX_SEC = 86_400
MAX_CODE_LEN = 40
MAX_LABEL_LEN = 60
MAX_NOTE_LEN = 500
MAX_GUN_LEN = 40
MAX_ENTRIES_PER_BATCH = 100
MAX_BATCHES_PER_CASE = 100

#: 逐秒明细只在窗口不超过该秒数时内嵌返回（大窗口用分段条表达）
GRID_LIMIT = 120

#: 判定结论码与中文标签
VERDICT_FULL = "full_disconnect"
VERDICT_DISPATCH = "check_dispatch"
VERDICT_PENDING = "pending"
VERDICT_LABELS: dict[str, str] = {
    VERDICT_FULL: "全程断连",
    VERDICT_DISPATCH: "继续查发单",
    VERDICT_PENDING: "待补查",
}

#: 秒级状态
ST_CONNECTED = CONNECTED
ST_DISCONNECTED = DISCONNECTED
ST_UNKNOWN = "unknown"
REASON_CONFIRMED = "confirmed"
REASON_MISSING = "missing"
REASON_CONFLICT = "conflict"
REASON_LABELS: dict[str, str] = {
    REASON_CONFIRMED: "记录一致",
    REASON_MISSING: "缺记录",
    REASON_CONFLICT: "记录矛盾",
}


class ReviewError(ValueError):
    """复盘输入不合法（HTTP 映射为 400）。"""

    status_code = 400


class ReviewNotFound(ReviewError):
    """复盘单或批次不存在（HTTP 映射为 404）。"""

    status_code = 404


# ---------------------------------------------------------------------------
# 输入归一化（对常见字段名/中英文枚举/数字字符串做宽容兼容，规范输出仍是小写字典）
# ---------------------------------------------------------------------------

_AP_EXACT: dict[str, str] = {
    "ap1": AP1, "ap-1": AP1, "ap_1": AP1, "ap 1": AP1, "ap1号": AP1,
    "1": AP1, "一": AP1, "a": AP1, "apa": AP1, "ap-a": AP1, "ap_a": AP1,
    "ap-a（接入点一）": AP1, "接入点一": AP1, "接入点1": AP1, "ap-a 接入点一": AP1,
    "ap2": AP2, "ap-2": AP2, "ap_2": AP2, "ap 2": AP2, "ap2号": AP2,
    "2": AP2, "二": AP2, "b": AP2, "apb": AP2, "ap-b": AP2, "ap_b": AP2,
    "ap-b（接入点二）": AP2, "接入点二": AP2, "接入点2": AP2, "ap-b 接入点二": AP2,
}

_STATUS_EXACT: dict[str, str] = {
    CONNECTED: CONNECTED, "connect": CONNECTED, "connection": CONNECTED,
    "connected ": CONNECTED, "online": CONNECTED, "up": CONNECTED, "on": CONNECTED,
    "linked": CONNECTED, "associated": CONNECTED, "ok": CONNECTED, "1": CONNECTED,
    "true": CONNECTED, "yes": CONNECTED,
    "连通": CONNECTED, "已连通": CONNECTED, "连接": CONNECTED, "已连接": CONNECTED,
    "接通": CONNECTED, "在线": CONNECTED, "通": CONNECTED, "正常": CONNECTED,
    DISCONNECTED: DISCONNECTED, "disconnect": DISCONNECTED, "disconnected ": DISCONNECTED,
    "offline": DISCONNECTED, "down": DISCONNECTED, "off": DISCONNECTED,
    "unlinked": DISCONNECTED, "broken": DISCONNECTED, "0": DISCONNECTED,
    "false": DISCONNECTED, "no": DISCONNECTED,
    "断连": DISCONNECTED, "已断连": DISCONNECTED, "断开": DISCONNECTED, "已断开": DISCONNECTED,
    "未连接": DISCONNECTED, "没连接": DISCONNECTED, "断线": DISCONNECTED,
    "离线": DISCONNECTED, "不通": DISCONNECTED, "异常": DISCONNECTED,
}


def _pick(raw: dict[str, Any], keys: tuple[str, ...]) -> Any:
    """按候选键名取第一个存在且非 None 的值。"""
    for key in keys:
        if key in raw and raw[key] is not None:
            return raw[key]
    return None


def parse_second(value: Any, field: str, *, lo: int = 0, hi: int = MAX_SEC) -> int:
    """把整数秒输入归一化为 int；接受 int / 整值 float / 数字字符串。"""
    if isinstance(value, bool):
        raise ReviewError(f"{field}必须是整数秒，不能是布尔值")
    if isinstance(value, int):
        iv = value
    elif isinstance(value, float) and value.is_integer():
        iv = int(value)
    elif isinstance(value, str) and re.fullmatch(r"\s*-?\d+\s*", value):
        iv = int(value.strip())
    else:
        raise ReviewError(f"{field}必须是整数秒（当前输入：{value!r}）")
    if not (lo <= iv <= hi):
        raise ReviewError(f"{field}需在 {lo}..{hi} 秒之间（当前为 {iv}）")
    return iv


def canonical_ap(raw: Any) -> str:
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        raise ReviewError("每条时段必须指定 AP（ap 只支持 ap1 / ap2）")
    if isinstance(raw, bool):
        raise ReviewError("AP 标识不能是布尔值")
    text = str(raw).strip().lower()
    compact = re.sub(r"[\s（）()]+", "", text)
    if compact in _AP_EXACT:
        return _AP_EXACT[compact]
    if text in _AP_EXACT:
        return _AP_EXACT[text]
    m = re.search(r"ap[\s_-]?([12])\b", text)
    if m:
        return AP1 if m.group(1) == "1" else AP2
    if "接入点一" in text or "接入点1" in text or "ap-a" in text or text == "a":
        return AP1
    if "接入点二" in text or "接入点2" in text or "ap-b" in text or text == "b":
        return AP2
    raise ReviewError(f"无法识别的 AP 标识 {raw!r}：只支持两个接入点 ap1 / ap2")


def canonical_status(raw: Any) -> str:
    if isinstance(raw, bool):
        return CONNECTED if raw else DISCONNECTED
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        raise ReviewError("每条时段必须指定状态（status=connected 连通 / disconnected 断连）")
    text = str(raw).strip().lower()
    compact = text.replace(" ", "")
    if compact in _STATUS_EXACT:
        return _STATUS_EXACT[compact]
    if text in _STATUS_EXACT:
        return _STATUS_EXACT[text]
    if "连" in text and "断" not in text and "未" not in text:
        return CONNECTED
    if "断" in text or "未连" in text or "离线" in text:
        return DISCONNECTED
    raise ReviewError(
        f"无法识别的连通状态 {raw!r}：只支持 connected（连通）或 disconnected（断连）"
    )


def _optional_text(value: Any, field: str, max_len: int) -> str:
    if value is None:
        return ""
    text = str(value).strip()
    if len(text) > max_len:
        raise ReviewError(f"{field}最长 {max_len} 个字符（当前 {len(text)}）")
    return text


def normalize_case(raw: Any) -> dict[str, Any]:
    """校验并归一化一笔复盘扫码单（不含批次）。"""
    if not isinstance(raw, dict):
        raise ReviewError("复盘单请求体必须是 JSON 对象")
    code = _pick(raw, ("code", "scan_code", "scanCode", "scan_no", "scanNo",
                       "scan_number", "scanNumber", "scan_id", "scanId", "扫码编号"))
    code = _optional_text(code, "扫码编号", MAX_CODE_LEN)
    if not code:
        raise ReviewError("扫码编号不能为空")
    scan_sec = parse_second(
        _pick(raw, ("scan_sec", "scan_second", "scan_time", "scan_at", "scan", "扫码秒")),
        "扫码秒 scan_sec",
    )
    deadline = parse_second(
        _pick(raw, ("deadline", "deadline_sec", "deadline_second", "due", "due_sec",
                    "limit", "limit_sec", "期限")),
        "期限 deadline",
    )
    if scan_sec > deadline:
        raise ReviewError(
            f"扫码秒 {scan_sec}s 晚于期限 {deadline}s；判定窗口要求扫码秒 ≤ 期限"
        )
    gun = _optional_text(
        _pick(raw, ("gun", "gun_id", "gun_no", "scanner", "device", "device_name", "盘点枪")),
        "盘点枪标识", MAX_GUN_LEN,
    )
    note = _optional_text(_pick(raw, ("note", "remark", "memo", "备注", "说明")),
                          "备注", MAX_NOTE_LEN)
    ap_names_raw = _pick(raw, ("ap_names", "apNames", "ap_name_map"))
    ap_names: dict[str, str] = {}
    if isinstance(ap_names_raw, dict):
        for ap in APS:
            name = ap_names_raw.get(ap) or ap_names_raw.get(AP_NAMES[ap])
            if name is not None:
                ap_names[ap] = _optional_text(name, f"{AP_NAMES[ap]} 名称", 30)
    return {
        "code": code,
        "scan_sec": scan_sec,
        "deadline": deadline,
        "gun": gun,
        "note": note,
        "ap_names": ap_names or dict(AP_NAMES),
    }


def normalize_entry(raw: Any, index: int) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ReviewError(f"第 {index + 1} 条时段必须是 JSON 对象")
    ap = canonical_ap(_pick(raw, ("ap", "ap_id", "apId", "ap_code", "apCode", "ap_name")))
    status = canonical_status(
        _pick(raw, ("status", "state", "conn_status", "connectivity", "connected",
                    "kind", "type", "连通状态"))
    )
    start = parse_second(
        _pick(raw, ("start", "start_sec", "start_second", "begin", "from", "start_time",
                    "开始秒", "开始")),
        f"第 {index + 1} 条时段（{AP_NAMES[ap]}）开始秒",
    )
    end = parse_second(
        _pick(raw, ("end", "end_sec", "end_second", "finish", "to", "end_time",
                    "结束秒", "结束")),
        f"第 {index + 1} 条时段（{AP_NAMES[ap]}）结束秒",
    )
    if start > end:
        raise ReviewError(
            f"第 {index + 1} 条时段（{AP_NAMES[ap]}，{status}）开始秒 {start} 晚于结束秒 {end}；"
            "区间为闭区间，要求开始 ≤ 结束"
        )
    return {"ap": ap, "status": status, "start": start, "end": end}


def normalize_batch(raw: Any) -> dict[str, Any]:
    """校验并归一化一个日志批次（若干 AP 时段条目）。"""
    if not isinstance(raw, dict):
        raise ReviewError("日志批次必须是 JSON 对象")
    label = _optional_text(
        _pick(raw, ("label", "name", "title", "batch_name", "batchName", "批次名", "标签")),
        "批次名称", MAX_LABEL_LEN,
    )
    entries_raw = _pick(raw, ("entries", "intervals", "logs", "records", "periods",
                              "items", "segments", "时段"))
    if not isinstance(entries_raw, list) or not entries_raw:
        raise ReviewError("每个批次至少包含一条 AP 连通/断连时段（entries 非空数组）")
    if len(entries_raw) > MAX_ENTRIES_PER_BATCH:
        raise ReviewError(f"单批最多 {MAX_ENTRIES_PER_BATCH} 条时段（当前 {len(entries_raw)}）")
    entries = [normalize_entry(item, i) for i, item in enumerate(entries_raw)]
    return {"label": label, "entries": entries}


# ---------------------------------------------------------------------------
# 核心判定：区间扫描 + 每秒状态归并
# ---------------------------------------------------------------------------

def _classify_counts(conn_count: int, disc_count: int) -> tuple[str, str]:
    if conn_count > 0 and disc_count > 0:
        return ST_UNKNOWN, REASON_CONFLICT
    if conn_count > 0:
        return ST_CONNECTED, REASON_CONFIRMED
    if disc_count > 0:
        return ST_DISCONNECTED, REASON_CONFIRMED
    return ST_UNKNOWN, REASON_MISSING


def aggregate_ap(ap: str, entries: list[dict[str, Any]], s: int, d: int) -> dict[str, Any]:
    """把某 AP 的全部时段记录聚合为窗口 [s,d] 内的 maximal 同态分段。

    使用整数秒闭区间的差分事件扫描：区间 ``[a,b]`` 在 ``a`` 加计数、在
    ``b+1`` 减计数；相邻且 ``(state, reason)`` 相同的分段合并。
    """
    events: dict[int, list[int]] = {}
    for e in entries:
        if e.get("ap") != ap:
            continue
        cs = max(int(e["start"]), s)
        ce = min(int(e["end"]), d)
        if cs > ce:
            continue  # 与判定窗口不相交
        bucket = events.setdefault(cs, [0, 0])
        if e["status"] == CONNECTED:
            bucket[0] += 1
        else:
            bucket[1] += 1
        end_event = events.setdefault(ce + 1, [0, 0])
        if e["status"] == CONNECTED:
            end_event[0] -= 1
        else:
            end_event[1] -= 1

    # 先把位置 <= s 的事件全部入账，得到第 s 秒的计数（覆盖起点早于窗口的区间）
    conn = disc = 0
    for pos in sorted(events):
        if pos <= s:
            dc, dd = events[pos]
            conn += dc
            disc += dd
        else:
            break

    raw_segments: list[tuple[int, int, str, str]] = []
    cur = s
    for pos in sorted(p for p in events if p > s):
        if pos > d + 1:
            break
        seg_end = min(pos - 1, d)
        if cur <= seg_end:
            state, reason = _classify_counts(conn, disc)
            raw_segments.append((cur, seg_end, state, reason))
        dc, dd = events[pos]
        conn += dc
        disc += dd
        cur = pos
        if cur > d:
            break
    if cur <= d:
        state, reason = _classify_counts(conn, disc)
        raw_segments.append((cur, d, state, reason))

    # 合并相邻同态分段（事件密集但计数语义未变时尤其需要）
    segments: list[dict[str, Any]] = []
    for st, en, state, reason in raw_segments:
        if segments and segments[-1]["end"] + 1 == st and segments[-1]["state"] == state \
                and segments[-1]["reason"] == reason:
            segments[-1]["end"] = en
            segments[-1]["seconds"] = segments[-1]["end"] - segments[-1]["start"] + 1
        else:
            segments.append({
                "start": st, "end": en, "state": state, "reason": reason,
                "seconds": en - st + 1,
            })

    coverage = {
        ST_CONNECTED: 0,
        ST_DISCONNECTED: 0,
        f"{ST_UNKNOWN}_{REASON_MISSING}": 0,
        f"{ST_UNKNOWN}_{REASON_CONFLICT}": 0,
    }
    for seg in segments:
        if seg["state"] == ST_CONNECTED:
            coverage[ST_CONNECTED] += seg["seconds"]
        elif seg["state"] == ST_DISCONNECTED:
            coverage[ST_DISCONNECTED] += seg["seconds"]
        elif seg["reason"] == REASON_CONFLICT:
            coverage[f"{ST_UNKNOWN}_{REASON_CONFLICT}"] += seg["seconds"]
        else:
            coverage[f"{ST_UNKNOWN}_{REASON_MISSING}"] += seg["seconds"]

    return {
        "ap": ap,
        "name": AP_NAMES[ap],
        "segments": segments,
        "coverage": coverage,
    }


def _merge_interval_list(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """把 ``{start,end,...}`` 列表按相邻/重叠合并（用于证据/待补查时段展示）。"""
    ordered = sorted(items, key=lambda x: (x["start"], x["end"]))
    merged: list[dict[str, Any]] = []
    for item in ordered:
        if merged and item["start"] <= merged[-1]["end"] + 1:
            merged[-1]["end"] = max(merged[-1]["end"], item["end"])
            merged[-1]["seconds"] = merged[-1]["end"] - merged[-1]["start"] + 1
        else:
            merged.append(dict(item))
    return merged


def judge(case: dict[str, Any], batches: list[dict[str, Any]] | None) -> dict[str, Any]:
    """对一笔复盘单及其当前剩余批次做判定，返回完整判定结果（纯函数）。"""
    s = int(case["scan_sec"])
    d = int(case["deadline"])
    if s > d:  # 防御：存储数据被手工改坏时
        raise ReviewError(f"扫码秒 {s} 晚于期限 {d}")
    window_seconds = d - s + 1
    ap_names = case.get("ap_names") or dict(AP_NAMES)

    all_entries: list[dict[str, Any]] = []
    batch_ids: list[str] = []
    for batch in batches or []:
        if not isinstance(batch, dict):
            continue
        bid = batch.get("id")
        if bid:
            batch_ids.append(str(bid))
        for entry in batch.get("entries", []) or []:
            if isinstance(entry, dict):
                all_entries.append(entry)

    ap_results: dict[str, Any] = {}
    for ap in APS:
        result = aggregate_ap(ap, all_entries, s, d)
        result["name"] = ap_names.get(ap) or AP_NAMES[ap]
        ap_results[ap] = result

    # 结论判定（顺序即需求优先级；两个条件在聚合语义下互斥）
    full_disconnect = all(
        seg["state"] == ST_DISCONNECTED
        for ap in APS for seg in ap_results[ap]["segments"]
    )
    connected_segments = [
        {"ap": ap, "ap_name": ap_results[ap]["name"], **seg}
        for ap in APS for seg in ap_results[ap]["segments"]
        if seg["state"] == ST_CONNECTED
    ]
    has_connected = bool(connected_segments)

    if full_disconnect:
        verdict = VERDICT_FULL
    elif has_connected:
        verdict = VERDICT_DISPATCH
    else:
        verdict = VERDICT_PENDING

    # 待补查时段：每个 AP 的未知分段（缺记录 / 矛盾分开列，相邻同因已在聚合时合并）
    pending: list[dict[str, Any]] = []
    for ap in APS:
        for seg in ap_results[ap]["segments"]:
            if seg["state"] != ST_UNKNOWN:
                continue
            pending.append({
                "ap": ap,
                "ap_name": ap_results[ap]["name"],
                "reason": seg["reason"],
                "reason_label": REASON_LABELS[seg["reason"]],
                "start": seg["start"],
                "end": seg["end"],
                "seconds": seg["seconds"],
            })
    pending.sort(key=lambda x: (APS.index(x["ap"]), x["start"], x["end"]))

    connected_evidence = _merge_interval_list([
        {"ap": c["ap"], "ap_name": c["ap_name"], "start": c["start"], "end": c["end"],
         "seconds": c["seconds"]}
        for c in connected_segments
    ])

    judgment: dict[str, Any] = {
        "verdict": verdict,
        "verdict_label": VERDICT_LABELS[verdict],
        "window": [s, d],
        "window_seconds": window_seconds,
        "batch_ids": batch_ids,
        "batch_count": len([b for b in (batches or []) if isinstance(b, dict)]),
        "entry_count": len(all_entries),
        "aps": ap_results,
        "connected_evidence": connected_evidence,
        "pending": pending,
        "summary": build_summary(case, verdict, ap_results, pending, connected_evidence),
    }

    # 小窗口附带逐秒状态网格，供页面逐秒核对 / 自测断言
    if window_seconds <= GRID_LIMIT:
        grid: list[dict[str, Any]] = []
        state_at: dict[str, dict[int, str]] = {}
        reason_at: dict[str, dict[int, str]] = {}
        for ap in APS:
            state_at[ap] = {}
            reason_at[ap] = {}
            for seg in ap_results[ap]["segments"]:
                for t in range(seg["start"], seg["end"] + 1):
                    state_at[ap][t] = seg["state"]
                    reason_at[ap][t] = seg["reason"]
        joint = {"both_disconnected": 0, "any_connected": 0, "undetermined": 0}
        for t in range(s, d + 1):
            row = {"t": t}
            for ap in APS:
                row[ap] = state_at[ap].get(t, ST_UNKNOWN)
                row[f"{ap}_reason"] = reason_at[ap].get(t, REASON_MISSING)
            grid.append(row)
            if row[AP1] == ST_CONNECTED or row[AP2] == ST_CONNECTED:
                joint["any_connected"] += 1
            elif row[AP1] == ST_DISCONNECTED and row[AP2] == ST_DISCONNECTED:
                joint["both_disconnected"] += 1
            else:
                joint["undetermined"] += 1
        judgment["grid"] = grid
        judgment["joint_counts"] = joint

    return judgment


def _fmt_intervals(items: list[dict[str, Any]]) -> str:
    return "、".join(f"{it['start']}–{it['end']}s（{it['seconds']}s）" for it in items)


def build_summary(case: dict[str, Any], verdict: str,
                  ap_results: dict[str, Any], pending: list[dict[str, Any]],
                  evidence: list[dict[str, Any]]) -> str:
    s, d = int(case["scan_sec"]), int(case["deadline"])
    head = f"扫码第 {s}s 至期限第 {d}s（闭区间，共 {d - s + 1} 秒）"
    if verdict == VERDICT_FULL:
        return (f"{head}内，AP-A 与 AP-B 在每一秒都有记录一致确认断连，"
                "判定为「全程断连」：逾期可由盘点枪在整个扫码—期限窗口内无 AP 连通解释。")
    if verdict == VERDICT_DISPATCH:
        ev = evidence[0] if evidence else None
        if ev is not None:
            more = f"等 {len(evidence)} 段" if len(evidence) > 1 else ""
            return (f"{head}内，{ev['ap_name']} 在 {ev['start']}–{ev['end']}s "
                    f"有 {ev['seconds']} 秒确认连通记录{more}；任一 AP 存在确认连通秒，"
                    "不能认定全程断连，请继续排查发单环节（扫码到发单、网络、单据状态）。")
        return f"{head}内存在确认连通秒，判定为「继续查发单」。"
    # pending
    parts: list[str] = []
    for ap in APS:
        items = [p for p in pending if p["ap"] == ap]
        if not items:
            continue
        missing = [p for p in items if p["reason"] == REASON_MISSING]
        conflict = [p for p in items if p["reason"] == REASON_CONFLICT]
        segs: list[str] = []
        if missing:
            segs.append("缺记录 " + _fmt_intervals(missing))
        if conflict:
            segs.append("记录矛盾 " + _fmt_intervals(conflict))
        parts.append(f"{AP_NAMES[ap]}：" + "；".join(segs))
    detail = "；".join(parts) if parts else "存在无法判定的秒"
    return (f"{head}内既不能确认两个 AP 全程断连，也没有任一 AP 的确认连通秒，"
            f"判定为「待补查」。{detail}。请值班员补录或核对相应批次后重判。")


def judge_request(body: Any) -> dict[str, Any]:
    """无状态判定入口：接受 ``{case: {...}, batches: [...]}`` 或扁平字段。"""
    if not isinstance(body, dict):
        raise ReviewError("请求体必须是 JSON 对象")
    case_raw = body.get("case")
    if isinstance(case_raw, dict):
        case = normalize_case(case_raw)
        batches_raw = body.get("batches", [])
    else:
        case = normalize_case(body)
        batches_raw = body.get("batches", [])
    if not isinstance(batches_raw, list):
        raise ReviewError("batches 必须是批次数组")
    batches = [normalize_batch(b) for b in batches_raw]
    return judge(case, batches)


# ---------------------------------------------------------------------------
# 序列化与演示数据
# ---------------------------------------------------------------------------

def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(6)}"


def serialize_case(case: dict[str, Any]) -> dict[str, Any]:
    """存储结构 → API 响应结构（附带实时判定）。"""
    return {
        "id": case["id"],
        "code": case["code"],
        "scan_sec": case["scan_sec"],
        "deadline": case["deadline"],
        "gun": case.get("gun", ""),
        "note": case.get("note", ""),
        "ap_names": case.get("ap_names") or dict(AP_NAMES),
        "seq": case.get("seq", 0),
        "created_at": case.get("created_at", ""),
        "updated_at": case.get("updated_at", ""),
        "batches": case.get("batches", []),
        "judgment": judge(case, case.get("batches", [])),
    }


def case_summary(case: dict[str, Any]) -> dict[str, Any]:
    detail = serialize_case(case)
    j = detail["judgment"]
    return {
        "id": detail["id"],
        "code": detail["code"],
        "scan_sec": detail["scan_sec"],
        "deadline": detail["deadline"],
        "gun": detail["gun"],
        "note": detail["note"],
        "created_at": detail["created_at"],
        "updated_at": detail["updated_at"],
        "batch_count": j["batch_count"],
        "entry_count": j["entry_count"],
        "verdict": j["verdict"],
        "verdict_label": j["verdict_label"],
        "pending_count": len(j["pending"]),
        "connected_seconds": sum(e["seconds"] for e in j["connected_evidence"]),
        "window_seconds": j["window_seconds"],
    }


def demo_cases() -> list[dict[str, Any]]:
    """三套覆盖三种结论的内置示例（幂等种子数据，编号固定便于识别）。"""
    return [
        {
            "code": "SCAN-DEMO-01",
            "scan_sec": 20,
            "deadline": 40,
            "gun": "盘点枪 G-07 · 冷库门",
            "note": "示例：两个 AP 在扫码—期限窗口内全程确认断连。",
            "batches": [
                {
                    "label": "示例批次①：门禁 AP 日志导出",
                    "entries": [
                        {"ap": AP1, "status": DISCONNECTED, "start": 20, "end": 40},
                        {"ap": AP2, "status": DISCONNECTED, "start": 20, "end": 40},
                    ],
                },
                {
                    "label": "示例批次②：值班手抄复核（重叠印证）",
                    "entries": [
                        {"ap": AP1, "status": DISCONNECTED, "start": 25, "end": 30},
                    ],
                },
            ],
        },
        {
            "code": "SCAN-DEMO-02",
            "scan_sec": 20,
            "deadline": 40,
            "gun": "盘点枪 G-03 · 冷库门",
            "note": "示例：AP-B 在第 31–35s 有确认连通，应转查发单。",
            "batches": [
                {
                    "label": "示例批次：AP 日志（含一段连通）",
                    "entries": [
                        {"ap": AP1, "status": DISCONNECTED, "start": 20, "end": 40},
                        {"ap": AP2, "status": DISCONNECTED, "start": 20, "end": 30},
                        {"ap": AP2, "status": CONNECTED, "start": 31, "end": 35},
                        {"ap": AP2, "status": DISCONNECTED, "start": 36, "end": 40},
                    ],
                },
            ],
        },
        {
            "code": "SCAN-DEMO-03",
            "scan_sec": 20,
            "deadline": 40,
            "gun": "盘点枪 G-11 · 冷库门",
            "note": "示例：两批记录在 AP-A 上整段矛盾，AP-B 后段缺记录，需补查。",
            "batches": [
                {
                    "label": "示例批次①：AP-B 全段 + AP-A 断连",
                    "entries": [
                        {"ap": AP1, "status": DISCONNECTED, "start": 20, "end": 40},
                        {"ap": AP2, "status": DISCONNECTED, "start": 20, "end": 30},
                    ],
                },
                {
                    "label": "示例批次②：另一来源 AP-A 连通（与①矛盾）",
                    "entries": [
                        {"ap": AP1, "status": CONNECTED, "start": 20, "end": 40},
                    ],
                },
            ],
        },
    ]


# ---------------------------------------------------------------------------
# JSON 文件存储（线程锁 + flock 跨进程 + 原子替换；兼容 gunicorn 多 worker）
# ---------------------------------------------------------------------------

class ReviewStore:
    """复盘单/批次的持久化存储。

    数据保存在单个 JSON 文件中；每次读改写都在进程内 ``RLock`` 与
    ``fcntl.flock`` 排他锁保护下进行，临时文件 + ``os.replace`` 原子落盘。
    """

    def __init__(self, path: str | Path | None = None):
        if path is None:
            path = os.environ.get("REVIEW_DATA_FILE") or DEFAULT_STORE_PATH
        self.path = Path(path)
        self._tlock = threading.RLock()
        self._lock_path = self.path.with_name(self.path.name + ".lock")

    # -- 底层读写 -----------------------------------------------------------

    def _load(self) -> dict[str, Any]:
        if not self.path.exists():
            return {"version": 1, "cases": []}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as exc:
            # 损坏文件先备份再以空库启动，避免页面被坏数据 permanently 卡死
            backup = self.path.with_name(
                f"{self.path.name}.corrupt-{time.strftime('%Y%m%d%H%M%S')}"
            )
            try:
                self.path.replace(backup)
            except OSError:
                pass
            raise ReviewError(f"复盘数据文件无法读取（已备份为 {backup.name}）：{exc}") from exc
        if not isinstance(data, dict) or not isinstance(data.get("cases"), list):
            raise ReviewError("复盘数据文件结构损坏：缺少 cases 数组")
        return data

    def _save(self, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(
            f".{self.path.name}.tmp-{os.getpid()}-{secrets.token_hex(4)}"
        )
        try:
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, self.path)
        finally:
            try:
                if tmp.exists():
                    tmp.unlink()
            except OSError:
                pass

    @contextmanager
    def _locked(self, exclusive: bool = True) -> Iterator[dict[str, Any]]:
        self._tlock.acquire()
        try:
            self._lock_path.parent.mkdir(parents=True, exist_ok=True)
            with open(self._lock_path, "a+", encoding="utf-8") as lf:
                fcntl.flock(lf.fileno(), fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
                try:
                    yield self._load()
                finally:
                    fcntl.flock(lf.fileno(), fcntl.LOCK_UN)
        finally:
            self._tlock.release()

    @contextmanager
    def _transaction(self) -> Iterator[dict[str, Any]]:
        """读改写事务：正常退出时原子写回，异常时不写。"""
        self._tlock.acquire()
        try:
            self._lock_path.parent.mkdir(parents=True, exist_ok=True)
            with open(self._lock_path, "a+", encoding="utf-8") as lf:
                fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
                try:
                    data = self._load()
                    yield data
                    self._save(data)
                finally:
                    fcntl.flock(lf.fileno(), fcntl.LOCK_UN)
        finally:
            self._tlock.release()

    # -- 查询 ---------------------------------------------------------------

    def list_cases(self) -> list[dict[str, Any]]:
        with self._locked(exclusive=False) as data:
            cases = list(data["cases"])
        cases.sort(key=lambda c: (c.get("seq", 0), c.get("created_at", "")), reverse=True)
        return cases

    def get_case(self, cid: str) -> dict[str, Any] | None:
        with self._locked(exclusive=False) as data:
            for case in data["cases"]:
                if case.get("id") == cid:
                    return json.loads(json.dumps(case, ensure_ascii=False))  # 深拷贝
        return None

    def find_by_code(self, code: str) -> dict[str, Any] | None:
        with self._locked(exclusive=False) as data:
            for case in data["cases"]:
                if case.get("code") == code:
                    return json.loads(json.dumps(case, ensure_ascii=False))
        return None

    # -- 写操作 -------------------------------------------------------------

    @staticmethod
    def _make_batch(batch_norm: dict[str, Any], now: str) -> dict[str, Any]:
        return {
            "id": new_id("b"),
            "label": batch_norm.get("label", ""),
            "created_at": now,
            "entries": [dict(e) for e in batch_norm["entries"]],
        }

    def create_case(self, case_norm: dict[str, Any],
                    batches: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        now = _now_iso()
        with self._transaction() as data:
            if any(c.get("code") == case_norm["code"] for c in data["cases"]):
                raise ReviewError(
                    f"扫码编号 {case_norm['code']} 已存在；请打开该复盘单继续补录批次"
                )
            seq = max((int(c.get("seq", 0)) for c in data["cases"]), default=0) + 1
            case = {
                "id": new_id("c"),
                "seq": seq,
                "code": case_norm["code"],
                "scan_sec": case_norm["scan_sec"],
                "deadline": case_norm["deadline"],
                "gun": case_norm.get("gun", ""),
                "note": case_norm.get("note", ""),
                "ap_names": case_norm.get("ap_names") or dict(AP_NAMES),
                "created_at": now,
                "updated_at": now,
                "batches": [],
            }
            for batch_norm in batches or []:
                if len(case["batches"]) >= MAX_BATCHES_PER_CASE:
                    raise ReviewError(f"单笔复盘最多 {MAX_BATCHES_PER_CASE} 个批次")
                case["batches"].append(self._make_batch(batch_norm, now))
            data["cases"].append(case)
            return json.loads(json.dumps(case, ensure_ascii=False))

    def add_batch(self, cid: str, batch_norm: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        now = _now_iso()
        with self._transaction() as data:
            case = next((c for c in data["cases"] if c.get("id") == cid), None)
            if case is None:
                raise ReviewNotFound(f"复盘单 {cid} 不存在")
            if len(case.get("batches", [])) >= MAX_BATCHES_PER_CASE:
                raise ReviewError(f"单笔复盘最多 {MAX_BATCHES_PER_CASE} 个批次")
            batch = self._make_batch(batch_norm, now)
            case.setdefault("batches", []).append(batch)
            case["updated_at"] = now
            return (json.loads(json.dumps(case, ensure_ascii=False)),
                    json.loads(json.dumps(batch, ensure_ascii=False)))

    def delete_batch(self, cid: str, bid: str) -> dict[str, Any]:
        with self._transaction() as data:
            case = next((c for c in data["cases"] if c.get("id") == cid), None)
            if case is None:
                raise ReviewNotFound(f"复盘单 {cid} 不存在")
            batches = case.get("batches", [])
            remaining = [b for b in batches if b.get("id") != bid]
            if len(remaining) == len(batches):
                raise ReviewNotFound(f"批次 {bid} 不存在（可能已被撤掉）")
            case["batches"] = remaining
            case["updated_at"] = _now_iso()
            return json.loads(json.dumps(case, ensure_ascii=False))

    def delete_case(self, cid: str) -> bool:
        with self._transaction() as data:
            before = len(data["cases"])
            data["cases"] = [c for c in data["cases"] if c.get("id") != cid]
            return len(data["cases"]) < before

    def seed_demo(self) -> list[dict[str, Any]]:
        """幂等载入三套示例：固定编号已存在则原样返回，不重复创建。"""
        result: list[dict[str, Any]] = []
        for spec in demo_cases():
            existing = self.find_by_code(spec["code"])
            if existing is not None:
                result.append(existing)
                continue
            case_norm = {k: spec[k] for k in ("code", "scan_sec", "deadline", "gun", "note")}
            case = self.create_case(case_norm, spec["batches"])
            result.append(case)
        return result
