"""Flask 演练台应用：冷库门 Wi-Fi 换接入点扫码逾期推演 + 现场复盘页。

路由
----
GET  /                     演练页面（调度推演）
GET  /review               现场复盘页（逾期扫码 + 两 AP 分批连通/断连核对）
GET  /api/health           健康检查
GET  /api/defaults         内置示例配置
POST /api/plan             提交配置，返回按时送达最多的初排（时间线/清单）
POST /api/reschedule       对当前计划中某次关联注入失败，从失败时刻续排

复盘 API（数据由 reviewengine.ReviewStore 持久化到 JSON 文件，多 worker 安全）
---------------------------------------------------------------------------
GET    /api/review/cases                       整批复盘单列表（含判定摘要）
POST   /api/review/cases                       新建复盘单（可同时带 batches）
GET    /api/review/cases/<cid>                 单笔复盘详情（含全部批次与判定）
DELETE /api/review/cases/<cid>                 删除整张复盘单
POST   /api/review/cases/<cid>/batches         给单笔复盘补录一个日志批次
DELETE /api/review/cases/<cid>/batches/<bid>   撤掉一批误录日志并重算判定
POST   /api/review/judge                       无状态判定预览（不落库）
POST   /api/review/seed                        幂等载入三套示例复盘数据
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any

from flask import Flask, jsonify, render_template, request

from reviewengine import (
    ReviewError,
    ReviewNotFound,
    ReviewStore,
    case_summary,
    judge_request,
    normalize_batch,
    normalize_case,
    serialize_case,
)
from simengine import (
    DEFAULT_CONFIG,
    ConfigError,
    normalize_config,
    plan_initial,
    reschedule_at,
)

logger = logging.getLogger("coldstore-drill")


def _review_error(exc: ReviewError) -> tuple[Any, int]:
    status = getattr(exc, "status_code", 400)
    return jsonify({"ok": False, "error": str(exc)}), status


def create_app(review_store: ReviewStore | None = None,
               review_data_file: str | Path | None = None) -> Flask:
    app = Flask(__name__)
    # 中文直接输出（Flask 3 的 JSON Provider 配置方式）
    app.json.ensure_ascii = False

    if review_store is None:
        data_file = review_data_file or os.environ.get("REVIEW_DATA_FILE")
        review_store = ReviewStore(data_file)
    app.extensions["review_store"] = review_store

    @app.get("/")
    def index() -> str:
        return render_template("index.html", default_config=DEFAULT_CONFIG)

    @app.get("/review")
    def review_page() -> str:
        return render_template("review.html")

    @app.get("/api/health")
    def health() -> tuple[Any, int]:
        return jsonify({"ok": True, "service": "coldstore-wifi-drill"}), 200

    @app.get("/api/defaults")
    def defaults() -> tuple[Any, int]:
        return jsonify({"ok": True, "config": DEFAULT_CONFIG}), 200

    @app.post("/api/plan")
    def api_plan() -> tuple[Any, int]:
        raw = request.get_json(silent=True)
        try:
            cfg = normalize_config(raw)
            result = plan_initial(cfg)
        except ConfigError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        except Exception:  # noqa: BLE001 - 演练工具需要把错误结构化返回页面
            logger.exception("初排计算失败")
            return jsonify({"ok": False, "error": "初排计算失败，请检查输入"}), 500
        return jsonify({"ok": True, "config": cfg, **result}), 200

    @app.post("/api/reschedule")
    def api_reschedule() -> tuple[Any, int]:
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return jsonify({"ok": False, "error": "请求体必须是 JSON 对象"}), 400
        try:
            cfg = normalize_config(body.get("config"))
            joins = body.get("joins")
            assoc_id = body.get("assoc_id")
            if not isinstance(joins, list) or not joins:
                raise ConfigError("缺少当前计划的 joins 接入序列")
            result = reschedule_at(cfg, joins, assoc_id)
        except ConfigError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        except Exception:  # noqa: BLE001
            logger.exception("失败续排计算失败")
            return jsonify({"ok": False, "error": "失败续排计算失败，请检查输入"}), 500
        return jsonify({"ok": True, "config": cfg, **result}), 200

    # ------------------------------------------------------------------
    # 现场复盘 API
    # ------------------------------------------------------------------

    def store() -> ReviewStore:
        return app.extensions["review_store"]

    @app.get("/api/review/cases")
    def review_cases_list() -> tuple[Any, int]:
        try:
            cases = store().list_cases()
            summaries = [case_summary(c) for c in cases]
            counts = {"total": len(summaries), "full_disconnect": 0,
                      "check_dispatch": 0, "pending": 0,
                      "batches": 0, "entries": 0}
            for item in summaries:
                counts[item["verdict"]] += 1
                counts["batches"] += item["batch_count"]
                counts["entries"] += item["entry_count"]
            return jsonify({"ok": True, "cases": summaries, "summary": counts}), 200
        except ReviewError as exc:
            return _review_error(exc)
        except Exception:  # noqa: BLE001
            logger.exception("复盘列表读取失败")
            return jsonify({"ok": False, "error": "复盘列表读取失败"}), 500

    @app.post("/api/review/cases")
    def review_case_create() -> tuple[Any, int]:
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return jsonify({"ok": False, "error": "请求体必须是 JSON 对象"}), 400
        try:
            case_norm = normalize_case(body)
            batches_raw = body.get("batches", [])
            if batches_raw is None:
                batches_raw = []
            if not isinstance(batches_raw, list):
                raise ReviewError("batches 必须是批次数组")
            batches = [normalize_batch(b) for b in batches_raw]
            case = store().create_case(case_norm, batches)
        except ReviewError as exc:
            return _review_error(exc)
        except Exception:  # noqa: BLE001
            logger.exception("复盘单创建失败")
            return jsonify({"ok": False, "error": "复盘单创建失败，请检查输入"}), 500
        return jsonify({"ok": True, "case": serialize_case(case)}), 200

    @app.get("/api/review/cases/<cid>")
    def review_case_detail(cid: str) -> tuple[Any, int]:
        try:
            case = store().get_case(cid)
            if case is None:
                raise ReviewNotFound(f"复盘单 {cid} 不存在")
            return jsonify({"ok": True, "case": serialize_case(case)}), 200
        except ReviewError as exc:
            return _review_error(exc)
        except Exception:  # noqa: BLE001
            logger.exception("复盘详情读取失败")
            return jsonify({"ok": False, "error": "复盘详情读取失败"}), 500

    @app.delete("/api/review/cases/<cid>")
    def review_case_delete(cid: str) -> tuple[Any, int]:
        try:
            deleted = store().delete_case(cid)
            if not deleted:
                raise ReviewNotFound(f"复盘单 {cid} 不存在")
            return jsonify({"ok": True, "deleted": cid}), 200
        except ReviewError as exc:
            return _review_error(exc)
        except Exception:  # noqa: BLE001
            logger.exception("复盘单删除失败")
            return jsonify({"ok": False, "error": "复盘单删除失败"}), 500

    @app.post("/api/review/cases/<cid>/batches")
    def review_batch_add(cid: str) -> tuple[Any, int]:
        body = request.get_json(silent=True)
        try:
            batch_norm = normalize_batch(body)
            case, _batch = store().add_batch(cid, batch_norm)
        except ReviewError as exc:
            return _review_error(exc)
        except Exception:  # noqa: BLE001
            logger.exception("复盘批次补录失败")
            return jsonify({"ok": False, "error": "批次补录失败，请检查输入"}), 500
        return jsonify({"ok": True, "case": serialize_case(case)}), 200

    @app.delete("/api/review/cases/<cid>/batches/<bid>")
    def review_batch_delete(cid: str, bid: str) -> tuple[Any, int]:
        try:
            case = store().delete_batch(cid, bid)
        except ReviewError as exc:
            return _review_error(exc)
        except Exception:  # noqa: BLE001
            logger.exception("复盘批次撤掉失败")
            return jsonify({"ok": False, "error": "批次撤掉失败"}), 500
        return jsonify({"ok": True, "case": serialize_case(case)}), 200

    @app.post("/api/review/judge")
    def review_judge_preview() -> tuple[Any, int]:
        body = request.get_json(silent=True)
        try:
            judgment = judge_request(body)
        except ReviewError as exc:
            return _review_error(exc)
        except Exception:  # noqa: BLE001
            logger.exception("复盘判定预览失败")
            return jsonify({"ok": False, "error": "判定预览失败，请检查输入"}), 500
        return jsonify({"ok": True, "judgment": judgment}), 200

    @app.post("/api/review/seed")
    def review_seed() -> tuple[Any, int]:
        try:
            cases = store().seed_demo()
            return jsonify({"ok": True, "cases": [serialize_case(c) for c in cases]}), 200
        except ReviewError as exc:
            return _review_error(exc)
        except Exception:  # noqa: BLE001
            logger.exception("示例复盘数据载入失败")
            return jsonify({"ok": False, "error": "示例数据载入失败"}), 500

    return app


app = create_app()


if __name__ == "__main__":
    # 本地自测直接运行；容器内使用 gunicorn（见 Dockerfile / docker-compose.yml）
    app.run(host="0.0.0.0", port=5000, debug=False)
