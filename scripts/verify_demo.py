#!/usr/bin/env python3
"""交付前实测脚本：用内置默认场景真实跑一遍两跳错窗试配。

输出：
  1. 默认参数下的全部可行开窗区间与推荐 t2；
  2. 推荐时刻的两跳控制帧发帧时序（含存储转发耦合）；
  3. 两口内置普通帧的逐帧时序与等待时间；
  4. 整微秒边界 t2=142 的超时控制帧诊断；
  5. 三类无解场景的超时帧定位；
  6. 关键不变量断言（失败则进程非零退出）。

用法：  .venv/bin/python scripts/verify_demo.py
"""

from __future__ import annotations

import os
import sys
from fractions import Fraction

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.engine import evaluate_t2, parse_config, simulate, solve  # noqa: E402
from app.traffic import DEFAULT_CONFIG  # noqa: E402


def line(char="=", n=78):
    print(char * n)


def fmt(x, d=3):
    if x is None:
        return "—"
    if isinstance(x, Fraction):
        x = float(x)
    if isinstance(x, (int, float)):
        if isinstance(x, float) and abs(x - round(x)) < 1e-9:
            return str(int(round(x)))
        return f"{x:.{d}f}".rstrip("0").rstrip(".")
    return str(x)


def print_config(cfg):
    print("试配参数：")
    print(f"  R1={fmt(cfg.rate1)} Mbps  R2={fmt(cfg.rate2)} Mbps  T={cfg.period} us")
    print(f"  第一口窗 w1=[{cfg.w1_start}, {cfg.w1_end}] us（宽 {cfg.w1_width}）")
    print(f"  第二口窗宽 W2={cfg.w2_width} us（t2 待求，整数 us）")
    print(f"  端到端时限 D={fmt(cfg.deadline)} us；控制帧 {cfg.ctrl_len} B；"
          f"跳间固定转发时延 {fmt(cfg.fwd_delay)} us")
    print(f"  控制帧串行时长：d1={fmt(cfg.d_ctrl1)} us，d2={fmt(cfg.d_ctrl2)} us")
    print(f"  第一口控制帧发完 c1_end={fmt(cfg.ctrl1_end)} us；"
          f"第二口就绪 arr2={fmt(cfg.ctrl2_ready)} us（收全+转发）")


def print_chain(sim, title):
    c = sim["chain"]
    h1, h2 = c["hop1"], c["hop2"]
    print(f"\n【{title}】 t2={sim['t2_us']} us  feasible={sim['feasible']}  "
          f"fail_mode={c['fail_mode']}")
    print("  两跳控制帧实发时序（同一 CTRL 帧，存储转发；赶不上本口窗尾不发）：")
    def tx(h):
        return (f"{fmt(h['actual_tx_start_us']):>7} -> {fmt(h['actual_tx_end_us']):>7}"
                if h["sent"] else "        未发出（无实发区间）")
    print(f"    第一口  窗[{h1['window_start_us']:>4},{h1['window_end_us']:>4}]  "
          f"实发[{tx(h1)}]  "
          f"试算[{fmt(h1['control_tx_start_us']):>7} -> {fmt(h1['control_tx_end_us']):>7}]  "
          f"窗余量 {fmt(h1['window_slack_us']):>6} us  sent={h1['sent']}")
    print(f"    第二口  窗[{h2['window_start_us']:>4},{h2['window_end_us']:>4}]  "
          f"实发[{tx(h2)}]  "
          f"试算[{fmt(h2['control_tx_start_us']):>7} -> {fmt(h2['control_tx_end_us']):>7}]  "
          f"窗余量 {fmt(h2['window_slack_us']):>6} us  "
          f"received={h2['received']} sent={h2['sent']}")
    print(f"    试算端到端完成 {fmt(c['e2e_completion_us'])} us / 时限 "
          f"{fmt(c['e2e_deadline_us'])} us（余量 {fmt(c['e2e_slack_us'])} us）  "
          f"实发完成={fmt(c['actual_completion_us'])} us")
    print("  检查项：" + "  ".join(
        f"{k}={'PASS' if v else 'FAIL'}" for k, v in sim["checks"].items()))


def print_ordinary(sim):
    for p in sim["ports"]:
        s = p["ordinary_stats"]
        print(f"\n  第{p['port']}口普通帧（R={fmt(p['rate_mbps'])} Mbps，"
              f"窗[{p['window']['start_us']},{p['window']['end_us']}]）"
              f"  统计：已发 {s['sent']}/{s['total']}，顺延 {s['deferred']}，"
              f"最大等待 {fmt(s['max_wait_us'])}，平均 {fmt(s['avg_wait_us'])} us")
        print("    " + f"{'帧ID':<7}{'到达':>7}{'长度B':>7}{'时长':>9}{'开始':>9}{'发完':>9}{'等待':>9}  状态/说明")
        for o in p["ordinary"]:
            print("    " + f"{o['id']:<7}{fmt(o['arrival_us'],0):>7}{o['length_bytes']:>7}"
                  f"{fmt(o['duration_us']):>9}{fmt(o['start_us']):>9}{fmt(o['end_us']):>9}"
                  f"{fmt(o['wait_us']):>9}  {o['status']} · {o['note']}")


def print_failure(f):
    print(f"\n  >>> 超时控制帧：{f['frame_id']}（{f['frame_name']}）")
    print(f"      一次试配 t2={f['trial_t2_us']} us；原因：{'；'.join(f['reasons'])}")
    print(f"      详情：{f['detail']}")
    if f.get("suggestion"):
        print(f"      建议：{f['suggestion']}")


def main() -> int:
    line()
    print("TSN 两跳错窗试配 —— 交付前实测脚本")
    line()

    cfg = parse_config(dict(DEFAULT_CONFIG))
    print_config(cfg)

    r = solve(cfg)
    print("\n求解结果（整微秒扫描）：")
    print(f"  扫描范围 t2 ∈ [{r['scan']['t2_min']}, {r['scan']['t2_max']}]，"
          f"候选 {r['scan']['candidates_scanned']} 个，步长 1 us")
    print(f"  可行时刻数 = {r['feasible_count']}，连续区间 = {r['feasible_ranges']}")
    print(f"  推荐 t2 = {r['recommended_t2_us']} us")
    for m in r["messages"]:
        print("  · " + m)

    rec_sim = r["rehearsal"]
    print_chain(rec_sim, "推荐时刻完整两跳演练")
    print_ordinary(rec_sim)

    # ---- 断言 1：推荐场景全部约束成立 ----
    assert rec_sim["feasible"], "推荐演练必须可行"
    assert r["feasible_ranges"] == [[143, 239]], r["feasible_ranges"]
    assert r["recommended_t2_us"] == 190
    c1 = evaluate_t2(cfg, 190)
    assert c1.ok
    # 两跳错窗：两个控制窗起点不同；控制帧时序满足存储转发
    h1 = rec_sim["chain"]["hop1"]
    h2 = rec_sim["chain"]["hop2"]
    assert h1["window_start_us"] != h2["window_start_us"], "两窗应当错开"
    assert h2["control_tx_start_us"] >= h1["control_tx_end_us"] + 2 - 1e-9
    print("\n[ASSERT] 推荐场景：97 个可行时刻、区间[143,239]、推荐190、"
          "两窗错开、存储转发耦合 —— PASS")

    # ---- 断言 2：整微秒边界 t2=142 超时 0.48us，能指出 CTRL@P2 ----
    bad = simulate(cfg, 142)
    print_chain(bad, "边界外时刻 t2=142（应失败）")
    print_failure(bad["failure"])
    assert not bad["feasible"]
    assert bad["failure"]["frame_id"] == "CTRL@P2"
    assert abs(bad["failure"]["window_overrun_us"] - 0.48) < 1e-9
    exact = evaluate_t2(cfg, 142)
    assert exact.ctrl2_end - exact.window_end == Fraction(12, 25)
    print("[ASSERT] t2=142 超第二口窗 0.48us（Fraction=12/25），定位 CTRL@P2 —— PASS")

    # ---- 断言 3：三类无解诊断 ----
    print("\n" + "-" * 78)
    print("无解场景 A：端到端时限收紧到 190 us（最早完成 202.48）")
    ra = solve(parse_config({**DEFAULT_CONFIG, "deadline_us": 190}))
    assert ra["feasible_count"] == 0 and ra["failure"]["frame_id"] == "CTRL@P2"
    assert ra["failure"]["timeout_kind"] == "deadline"
    assert ra["failure"]["trial_t2_us"] == 143
    assert ra["failure"]["sent"] and ra["failure"]["window_overrun_us"] == 0
    assert ra["rehearsal"]["chain"]["fail_mode"] == "late"
    assert ra["rehearsal"]["chain"]["hop2"]["sent"]
    print_failure(ra["failure"])

    print("\n无解场景 B：第一口窗宽 8 us < 控制帧时长 10.24 us")
    rb = solve(parse_config({**DEFAULT_CONFIG, "w1_width_us": 8}))
    assert rb["feasible_count"] == 0 and rb["failure"]["frame_id"] == "CTRL@P1"
    ramp = rb["rehearsal"]
    assert ramp["chain"]["fail_mode"] == "hop1_blocked"
    assert not ramp["chain"]["hop1"]["sent"]
    assert not ramp["chain"]["hop2"]["received"]
    assert ramp["ports"][1]["control"]["status"] == "not_received"
    print_failure(rb["failure"])

    print("\n无解场景 C：第二口窗宽 8 us < 控制帧时长 10.24 us")
    rc = solve(parse_config({**DEFAULT_CONFIG, "w2_width_us": 8}))
    assert rc["feasible_count"] == 0 and rc["failure"]["frame_id"] == "CTRL@P2"
    assert rc["failure"]["send_status"] == "blocked_window"
    assert rc["failure"]["hop2_received"] and not rc["failure"]["hop2_sent"]
    print_failure(rc["failure"])

    # ---- 断言 3b：帧已发完但迟到（两跳实发时序保留，只报超时） ----
    print("\n" + "-" * 78)
    print("迟到场景 D：t2=240，两跳都在窗内发完但超过端到端时限")
    late = simulate(cfg, 240)
    print_chain(late, "两跳实发但迟到 t2=240")
    print_failure(late["failure"])
    assert not late["feasible"]
    assert late["chain"]["fail_mode"] == "late"
    assert late["chain"]["hop1"]["sent"] and late["chain"]["hop2"]["sent"]
    assert abs(late["chain"]["actual_completion_us"] - 250.24) < 1e-9
    assert late["failure"]["timeout_kind"] == "deadline"
    assert late["failure"]["window_overrun_us"] == 0
    assert late["failure"]["deadline_overrun_us"] > 0
    # 第一口拦帧：t2=142 第二口未发出，实发区间为空
    blocked = simulate(cfg, 142)
    assert not blocked["chain"]["hop2"]["sent"]
    assert blocked["chain"]["hop2"]["actual_tx_end_us"] is None
    kinds2 = [s["kind"] for s in blocked["ports"][1]["segments"]]
    assert "control" not in kinds2
    print("[ASSERT] 第一口拦帧/第二口拦帧/两跳实发但迟到三态与实发时序规则 —— PASS")

    # ---- 断言 4：普通帧规则不变量（推荐演练） ----
    for p in rec_sim["ports"]:
        ws, we = p["window"]["start_us"], p["window"]["end_us"]
        sent = [o for o in p["ordinary"] if o["status"] == "sent"]
        for o in sent:
            assert o["end_us"] <= cfg.period + 1e-9
            assert o["end_us"] <= ws + 1e-9 or o["start_us"] >= we - 1e-9
        iv = sorted((o["start_us"], o["end_us"]) for o in sent)
        for (_, e1), (s2, _) in zip(iv, iv[1:]):
            assert e1 <= s2 + 1e-9
    print("\n[ASSERT] 普通帧：不越窗、不重叠、非抢占、等待时间可核对 —— PASS")

    line()
    print("VERIFY_OK：所有实测断言通过。")
    line()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
