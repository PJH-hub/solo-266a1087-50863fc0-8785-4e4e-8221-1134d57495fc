#!/usr/bin/env python3
"""对正在运行的服务做真实 HTTP 实测（默认 http://127.0.0.1:8000）。

先启动服务：
    .venv/bin/gunicorn --bind 127.0.0.1:8000 app:app
再运行：
    .venv/bin/python scripts/http_check.py [base_url]
"""

from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
DEFAULT_CONFIG = {
    "rate1_mbps": 100, "rate2_mbps": 100, "period_us": 1000,
    "w1_start_us": 180, "w1_width_us": 40, "w2_width_us": 60,
    "deadline_us": 250,
}
failures: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(f"[{'PASS' if cond else 'FAIL'}] {name} {detail}")
    if not cond:
        failures.append(name)


def get(path: str):
    req = urllib.request.Request(BASE + path)
    with urllib.request.urlopen(req, timeout=10) as resp:
        return resp.status, resp.read().decode("utf-8"), dict(resp.headers)


def post(path: str, body: dict):
    data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(BASE + path, data=data,
                                 headers={"Content-Type": "application/json"},
                                 method="POST")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


def main() -> int:
    print(f"HTTP 实测目标：{BASE}")
    print("=" * 78)

    status, text, _ = get("/api/health")
    health = json.loads(text)
    check("GET /api/health 200", status == 200 and health["status"] == "ok",
          f"-> {health}")

    status, html, _ = get("/")
    check("GET / 页面 200 且含标题/脚本",
          status == 200 and "两跳错窗试配台" in html and "app.js" in html,
          f"({len(html)} bytes)")

    for asset in ("/static/js/app.js", "/static/css/styles.css"):
        st, body, headers = get(asset)
        check(f"GET {asset} 200", st == 200 and len(body) > 1000,
              f"({len(body)} bytes, {headers.get('Content-Type')})")

    status, text, _ = get("/api/defaults")
    defaults = json.loads(text)
    check("GET /api/defaults 含内置流量",
          status == 200 and "ports" in defaults["traffic"]
          and len(defaults["traffic"]["ports"]["1"]) == 12
          and len(defaults["traffic"]["ports"]["2"]) == 13,
          f"P1={len(defaults['traffic']['ports']['1'])}帧 P2={len(defaults['traffic']['ports']['2'])}帧")

    status, body = post("/api/solve", dict(DEFAULT_CONFIG))
    check("POST /api/solve 默认场景 200", status == 200 and body["ok"])
    r = body["result"]
    check("默认求解 97 个可行时刻 / 区间[143,239] / 推荐190",
          r["feasible_count"] == 97 and r["feasible_ranges"] == [[143, 239]]
          and r["recommended_t2_us"] == 190,
          f"count={r['feasible_count']} ranges={r['feasible_ranges']} rec={r['recommended_t2_us']}")
    ch = r["rehearsal"]["chain"]
    print(f"  推荐 t2=190 两跳时序：")
    print(f"    P1 窗[{ch['hop1']['window_start_us']},{ch['hop1']['window_end_us']}] "
          f"CTRL[{ch['hop1']['control_tx_start_us']}->{ch['hop1']['control_tx_end_us']}]")
    print(f"    P2 窗[{ch['hop2']['window_start_us']},{ch['hop2']['window_end_us']}] "
          f"CTRL[{ch['hop2']['control_tx_start_us']}->{ch['hop2']['control_tx_end_us']}] "
          f"E2E完成={ch['e2e_completion_us']}/D={ch['e2e_deadline_us']}")
    check("推荐演练全部检查通过", r["rehearsal"]["feasible"]
          and all(r["rehearsal"]["checks"].values()))
    check("两窗错开（180 vs 190）",
          ch["hop1"]["window_start_us"] != ch["hop2"]["window_start_us"])
    check("存储转发：P2开始 >= P1发完+2us",
          ch["hop2"]["control_tx_start_us"] >= ch["hop1"]["control_tx_end_us"] + 2 - 1e-9)

    status, body = post("/api/simulate", dict(DEFAULT_CONFIG, t2_us=142))
    sim = body["simulation"]
    check("POST /api/simulate t2=142 返回失败诊断",
          status == 200 and not sim["feasible"]
          and sim["failure"]["frame_id"] == "CTRL@P2"
          and abs(sim["failure"]["window_overrun_us"] - 0.48) < 1e-6,
          f"overrun={sim['failure']['window_overrun_us']}")
    check("t2=142 第二口实发拦截：hop2 未发出、实发区间为空",
          not sim["chain"]["hop2"]["sent"]
          and sim["chain"]["hop2"]["actual_tx_end_us"] is None
          and sim["failure"]["send_status"] == "blocked_window",
          f"status={sim['failure']['send_status']} "
          f"actual={sim['chain']['hop2']['actual_tx_end_us']}")
    kinds2 = [s["kind"] for s in sim["ports"][1]["segments"]]
    check("t2=142 第二口时序片不含控制帧实发条", "control" not in kinds2,
          f"kinds={kinds2}")

    status, body = post("/api/simulate", dict(DEFAULT_CONFIG, t2_us=190))
    check("POST /api/simulate t2=190 通过",
          status == 200 and body["simulation"]["feasible"])
    check("t2=190 第二口实发区间为 [192.24, 202.48]",
          body["simulation"]["chain"]["hop2"]["sent"]
          and abs(body["simulation"]["chain"]["hop2"]["actual_tx_start_us"] - 192.24) < 1e-6
          and abs(body["simulation"]["chain"]["hop2"]["actual_tx_end_us"] - 202.48) < 1e-6)

    # 帧已发完但迟到：两跳都实发，只报端到端超时
    status, body = post("/api/simulate", dict(DEFAULT_CONFIG, t2_us=240))
    sim_late = body["simulation"]
    check("t2=240 两跳实发但迟到：保持两跳时序并报超时",
          status == 200 and not sim_late["feasible"]
          and sim_late["chain"]["hop1"]["sent"]
          and sim_late["chain"]["hop2"]["sent"]
          and sim_late["failure"]["timeout_kind"] == "deadline"
          and sim_late["failure"]["window_overrun_us"] == 0
          and sim_late["failure"]["deadline_overrun_us"] > 0,
          f"mode={sim_late['chain']['fail_mode']} "
          f"dl_over={sim_late['failure']['deadline_overrun_us']}")

    # 第一口拦帧：第二口标为未收到
    status, body = post("/api/simulate", dict(DEFAULT_CONFIG, w1_width_us=8, t2_us=190))
    sim_h1 = body["simulation"]
    check("第一口拦帧：第二口标为未收到、无实发条",
          status == 200 and sim_h1["chain"]["fail_mode"] == "hop1_blocked"
          and not sim_h1["chain"]["hop1"]["sent"]
          and not sim_h1["chain"]["hop2"]["received"]
          and sim_h1["ports"][1]["control"]["status"] == "not_received"
          and "control" not in [s["kind"] for s in sim_h1["ports"][1]["segments"]],
          f"p2={sim_h1['ports'][1]['control']['status']}")

    status, body = post("/api/solve", dict(DEFAULT_CONFIG, deadline_us=190))
    r2 = body["result"]
    check("时限收紧到190 -> 无解且定位 CTRL@P2",
          status == 200 and r2["feasible_count"] == 0
          and r2["failure"]["frame_id"] == "CTRL@P2"
          and r2["failure"]["deadline_overrun_us"] > 0,
          f"dl_over={r2['failure']['deadline_overrun_us']} trial={r2['failure']['trial_t2_us']}")
    check("时限收紧附带诊断演练：两口均实发、仅迟到",
          r2["failure"]["timeout_kind"] == "deadline"
          and r2["failure"]["sent"] and r2["failure"]["hop2_received"]
          and r2["rehearsal"]["chain"]["fail_mode"] == "late",
          f"trial={r2['failure']['trial_t2_us']} "
          f"mode={r2['rehearsal']['chain']['fail_mode']}")

    status, body = post("/api/solve", dict(DEFAULT_CONFIG, w1_width_us=8))
    r3 = body["result"]
    check("第一口窗宽8 -> 无解且定位 CTRL@P1",
          status == 200 and r3["failure"]["frame_id"] == "CTRL@P1")

    status, body = post("/api/solve", dict(DEFAULT_CONFIG, w1_start_us=990, w1_width_us=40))
    check("越界窗参数 -> 400 + field",
          status == 400 and body.get("ok") is False and body.get("field") == "w1_width_us",
          body.get("error", ""))

    status, body = post("/api/simulate", dict(DEFAULT_CONFIG, t2_us=99999))
    check("非法 t2 -> 400 + field=t2_us",
          status == 400 and body.get("field") == "t2_us", body.get("error", ""))

    print("=" * 78)
    if failures:
        print(f"HTTP_CHECK_FAIL：{len(failures)} 项失败：{failures}")
        return 1
    print("HTTP_CHECK_OK：真实 HTTP 实测全部通过。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
