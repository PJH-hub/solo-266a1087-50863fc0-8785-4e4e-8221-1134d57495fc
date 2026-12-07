"""HTTP 路由：页面、默认参数、求解与单次试配演练。"""

from __future__ import annotations

from typing import Any

from flask import Blueprint, jsonify, render_template, request

from .engine import ConfigError, parse_config, simulate, solve
from .traffic import DEFAULT_CONFIG, ordinary_catalog

bp = Blueprint("tsn", __name__)


def _payload() -> dict[str, Any]:
    """同时支持 JSON 与 form-urlencoded 提交。"""
    data = request.get_json(silent=True)
    if isinstance(data, dict):
        return data
    if request.form:
        return request.form.to_dict()
    return {}


@bp.get("/")
def index() -> str:
    return render_template("index.html")


@bp.get("/api/health")
def health():
    return jsonify({"status": "ok", "service": "tsn-two-hop-window-trial"})


@bp.get("/api/defaults")
def defaults():
    return jsonify({
        "config": DEFAULT_CONFIG,
        "traffic": ordinary_catalog(),
    })


@bp.post("/api/solve")
def api_solve():
    try:
        cfg = parse_config(_payload())
        return jsonify({"ok": True, "result": solve(cfg)})
    except ConfigError as exc:
        return jsonify({"ok": False, "error": exc.message,
                       "field": exc.field}), 400


@bp.post("/api/simulate")
def api_simulate():
    try:
        data = _payload()
        cfg = parse_config(data)
        t2_raw = data.get("t2_us", data.get("t2", None))
        if t2_raw is None or str(t2_raw).strip() == "":
            # 未指定时刻时，等价于求解并演练推荐时刻。
            result = solve(cfg)
            return jsonify({"ok": True, "result": result,
                            "simulation": result["rehearsal"]})
        if isinstance(t2_raw, bool):
            raise ConfigError("t2_us 必须是整数微秒", "t2_us")
        try:
            t2 = int(str(t2_raw).strip())
        except (ValueError, TypeError) as exc:
            raise ConfigError("第二口开窗时刻 t2 必须是整数微秒",
                              "t2_us") from exc
        return jsonify({"ok": True, "simulation": simulate(cfg, t2)})
    except ConfigError as exc:
        return jsonify({"ok": False, "error": exc.message,
                       "field": exc.field}), 400
