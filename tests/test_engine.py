"""引擎单元/不变量测试：精确边界、两跳耦合、普通帧调度规则、无解诊断。"""

import os
import sys
import unittest
from fractions import Fraction

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.engine import (  # noqa: E402
    ConfigError,
    evaluate_t2,
    parse_config,
    schedule_ordinary,
    simulate,
    solve,
    builtin_jobs,
)
from app.traffic import DEFAULT_CONFIG  # noqa: E402


def default_cfg(**overrides):
    data = dict(DEFAULT_CONFIG)
    data.update(overrides)
    return parse_config(data)


class DefaultScenarioTests(unittest.TestCase):
    def setUp(self):
        self.cfg = default_cfg()
        self.result = solve(self.cfg)

    def test_default_feasible_range_and_recommendation(self):
        r = self.result
        self.assertEqual(r["feasible_count"], 97)
        self.assertEqual(r["feasible_ranges"], [[143, 239]])
        self.assertEqual(r["recommended_t2_us"], 190)
        self.assertTrue(r["hop1_window_ok"])
        self.assertIsNone(r["failure"])
        sim = r["rehearsal"]
        self.assertTrue(sim["feasible"])
        self.assertTrue(all(sim["checks"].values()))

    def test_integer_microsecond_boundary_is_exact(self):
        # t2=142：窗尾 202 < 控制帧发完 202.48，超 0.48 us（Fraction 精确）
        bad = evaluate_t2(self.cfg, 142)
        self.assertFalse(bad.ok)
        self.assertEqual(bad.ctrl2_end - bad.window_end, Fraction(12, 25))
        self.assertEqual(float(bad.ctrl2_end - bad.window_end), 0.48)

        # t2=143：窗尾 203 >= 202.48，可行，窗余量 0.52 us
        good = evaluate_t2(self.cfg, 143)
        self.assertTrue(good.window_ok)
        self.assertEqual(good.window_slack, Fraction(13, 25))

        sim_bad = simulate(self.cfg, 142)
        self.assertFalse(sim_bad["feasible"])
        self.assertEqual(sim_bad["failure"]["frame_id"], "CTRL@P2")
        self.assertAlmostEqual(sim_bad["failure"]["window_overrun_us"], 0.48, places=6)

    def test_scan_matches_independent_bruteforce(self):
        lo, hi = 0, self.cfg.period - self.cfg.w2_width
        expected = [t for t in range(lo, hi + 1) if evaluate_t2(self.cfg, t).ok]
        self.assertEqual(self.result["feasible_opens"], expected[:2000])
        self.assertEqual(self.result["feasible_count"], len(expected))

    def test_store_forward_coupling(self):
        # 第二口控制帧开始不得早于第一口发全 + 固定转发时延
        for t in [0, 142, 143, 190, 239, 240, 940]:
            c = evaluate_t2(self.cfg, t)
            self.assertGreaterEqual(c.ctrl2_start, self.cfg.ctrl2_ready)
        sim = self.result["rehearsal"]
        h1_end = sim["chain"]["hop1"]["control_tx_end_us"]
        ready = sim["chain"]["between_hops"]["port2_ready_us"]
        self.assertAlmostEqual(ready, h1_end + 2.0, places=6)


class OrdinarySchedulerInvariantTests(unittest.TestCase):
    def _check_port(self, cfg, t2, port):
        sim = simulate(cfg, t2)
        p = sim["ports"][port - 1]
        ws, we = p["window"]["start_us"], p["window"]["end_us"]
        sent = [o for o in p["ordinary"] if o["status"] == "sent"]

        # 所有已发普通帧完整落在周期内
        for o in sent:
            self.assertGreaterEqual(o["start_us"], 0)
            self.assertLessEqual(o["end_us"], cfg.period + 1e-9)
            # 不得覆盖控制窗
            self.assertTrue(
                o["end_us"] <= ws + 1e-9 or o["start_us"] >= we - 1e-9,
                f"{o['id']} 覆盖控制窗 [{ws},{we}]: {o['start_us']}-{o['end_us']}")
            # 等待时间 = 开始 - 到达
            self.assertAlmostEqual(o["wait_us"], o["start_us"] - o["arrival_us"],
                                    places=5)

        # 已发帧之间互不重叠（非抢占 + FIFO 串行）
        intervals = sorted((o["start_us"], o["end_us"], o["id"]) for o in sent)
        for (s1, e1, id1), (s2, e2, id2) in zip(intervals, intervals[1:]):
            self.assertLessEqual(e1, s2 + 1e-9, f"{id1} 与 {id2} 发送重叠")

        # 控制帧位于窗内，且与普通帧不重叠（普通帧被整窗排除）
        c = p["control"]
        self.assertGreaterEqual(c["tx_start_us"], ws - 1e-9)
        self.assertLessEqual(c["tx_end_us"], we + 1e-9)
        for o in sent:
            overlap = not (o["end_us"] <= c["tx_start_us"] + 1e-9
                           or o["start_us"] >= c["tx_end_us"] - 1e-9)
            self.assertFalse(overlap, f"普通帧 {o['id']} 与控制帧重叠")
        return p

    def test_default_rehearsal_schedule_invariants(self):
        cfg = default_cfg()
        p1 = self._check_port(cfg, 190, 1)
        p2 = self._check_port(cfg, 190, 2)

        # 窗前放不下的超长帧被“提前停发”，改到窗结束时刻才启动
        o1_04 = next(o for o in p1["ordinary"] if o["id"] == "O1-04")
        self.assertEqual(o1_04["status"], "sent")
        self.assertEqual(o1_04["start_us"], 220)   # 第一口窗尾
        self.assertEqual(o1_04["wait_us"], 90)     # 130 到达 -> 220 开始

        o2_04 = next(o for o in p2["ordinary"] if o["id"] == "O2-04")
        self.assertEqual(o2_04["start_us"], 250)   # 推荐 t2=190 + W2=60
        self.assertEqual(o2_04["wait_us"], 85)     # 165 到达 -> 250

        # 默认场景所有内置帧都能在一个周期内安排
        self.assertEqual(p1["ordinary_stats"]["deferred"], 0)
        self.assertEqual(p2["ordinary_stats"]["deferred"], 0)

    def test_shifted_window_changes_guardband(self):
        cfg = default_cfg()
        # 第二口窗提前到 t2=143（窗 [143,203]）：
        # O2-03（1450B@100M = 116us，45 到达）原本在默认窗 [190,250] 下
        # 能在窗前发完（45+116=161<=190）；窗前移后 45+116=161>143，
        # 它会越过窗沿，被提前停发并改到窗尾 203 启动，占用到 319。
        # FIFO 下 O2-04（1024B）只能排在 319 开始。
        p2 = self._check_port(cfg, 143, 2)
        o2_03 = next(o for o in p2["ordinary"] if o["id"] == "O2-03")
        self.assertEqual(o2_03["start_us"], 203)
        self.assertEqual(o2_03["end_us"], 319)
        self.assertEqual(o2_03["wait_us"], 158)  # 203 - 45
        o2_04 = next(o for o in p2["ordinary"] if o["id"] == "O2-04")
        self.assertEqual(o2_04["start_us"], 319)
        self.assertLessEqual(o2_04["end_us"], cfg.period)

    def test_direct_scheduler_small_horizon_marks_deferred(self):
        jobs = builtin_jobs(1)
        # 周期只有 120us、窗 [60,90]：大量帧排不下 -> 出现 deferred 且不抛异常
        out = schedule_ordinary(jobs, 60, 30, Fraction(100), horizon=120)
        self.assertTrue(any(o["status"] == "deferred" for o in out))
        for o in out:
            if o["status"] == "sent":
                self.assertLessEqual(o["end_us"], 120 + 1e-9)


class DiagnosisTests(unittest.TestCase):
    def test_first_hop_window_too_narrow_names_ctrl_p1(self):
        cfg = default_cfg(w1_width_us=8)  # 128B@100M 需要 10.24us
        r = solve(cfg)
        self.assertEqual(r["feasible_count"], 0)
        self.assertEqual(r["feasible_ranges"], [])
        f = r["failure"]
        self.assertEqual(f["frame_id"], "CTRL@P1")
        self.assertGreater(f["overrun_us"] if "overrun_us" in f else 0, 0)
        self.assertIn("第一口", f["detail"])

    def test_tight_deadline_names_ctrl_p2_timeout(self):
        cfg = default_cfg(deadline_us=190)  # 最早完成 202.48
        r = solve(cfg)
        self.assertEqual(r["feasible_count"], 0)
        f = r["failure"]
        self.assertEqual(f["frame_id"], "CTRL@P2")
        self.assertGreater(f["deadline_overrun_us"], 0)
        # 诊断试配优先选“两口都能在窗内发完、只是迟到”的时刻（143，窗尾 203），
        # 而不是永远赶不上窗尾的 130；这样附带的演练能直接核对两跳实发时序。
        self.assertEqual(f["trial_t2_us"], 143)
        self.assertEqual(f["timeout_kind"], "deadline")
        self.assertTrue(f["sent"])
        self.assertEqual(f["window_overrun_us"], 0)
        cand = evaluate_t2(cfg, 143)
        self.assertEqual(f["deadline_overrun_us"],
                         float(cand.ctrl2_end - cfg.deadline))
        sim = r["rehearsal"]
        self.assertEqual(sim["chain"]["fail_mode"], "late")
        self.assertTrue(sim["chain"]["hop1"]["sent"])
        self.assertTrue(sim["chain"]["hop2"]["sent"])

    def test_second_window_too_narrow_names_ctrl_p2(self):
        cfg = default_cfg(w2_width_us=8)
        r = solve(cfg)
        self.assertEqual(r["feasible_count"], 0)
        f = r["failure"]
        self.assertEqual(f["frame_id"], "CTRL@P2")
        self.assertGreaterEqual(f["window_overrun_us"], 10.24 - 8 - 1e-9)

    def test_manual_infeasible_t_returns_failure_in_simulation(self):
        cfg = default_cfg()
        sim = simulate(cfg, 142)
        self.assertFalse(sim["feasible"])
        self.assertEqual(sim["failure"]["frame_id"], "CTRL@P2")
        self.assertIn("0.48", str(sim["failure"]["window_overrun_us"]))


class ActualSendRuleTests(unittest.TestCase):
    """实发规则：赶不上本口窗尾不发出；第一口未发时第二口标为未收到。"""

    def test_hop2_blocked_when_frame_would_miss_window(self):
        cfg = default_cfg()
        sim = simulate(cfg, 142)  # 窗 [142,202]，试算发完 202.48
        self.assertFalse(sim["feasible"])
        self.assertEqual(sim["chain"]["fail_mode"], "hop2_blocked")
        h2 = sim["chain"]["hop2"]
        self.assertTrue(sim["chain"]["hop1"]["sent"])
        self.assertTrue(h2["received"])
        self.assertFalse(h2["sent"])
        self.assertIsNone(h2["actual_tx_start_us"])
        self.assertIsNone(h2["actual_tx_end_us"])
        p1, p2 = sim["ports"]
        self.assertTrue(p1["control"]["sent"])
        self.assertEqual(p2["control"]["status"], "blocked_window")
        self.assertFalse(p2["control"]["sent"])
        # 试算字段仍沿用原含义：控制帧若发出会在 192.24 开始、202.48 发完
        self.assertAlmostEqual(p2["control"]["tx_start_us"], 192.24)
        self.assertAlmostEqual(p2["control"]["tx_end_us"], 202.48)
        self.assertAlmostEqual(p2["control"]["window_miss_us"], 0.48)
        # 时间轴片段不再包含第二口控制帧的实发条
        kinds = [s["kind"] for s in p2["segments"]]
        self.assertNotIn("control", kinds)
        self.assertIn("control", [s["kind"] for s in p1["segments"]])
        # 失败诊断：第二口未发出，附带的演练也遵循同一实发规则
        f = sim["failure"]
        self.assertEqual(f["frame_id"], "CTRL@P2")
        self.assertEqual(f["send_status"], "blocked_window")
        self.assertFalse(f["sent"])
        self.assertTrue(f["hop1_sent"])
        self.assertTrue(f["hop2_received"])
        self.assertFalse(f["hop2_sent"])
        self.assertIsNone(f["actual_tx_end_us"])

    def test_hop1_blocked_marks_hop2_not_received(self):
        # 第一口窗宽 8 us < 10.24 us：本口不发出，第二口收不到。
        cfg = default_cfg(w1_width_us=8)
        sim = simulate(cfg, 190)
        self.assertFalse(sim["feasible"])
        self.assertEqual(sim["chain"]["fail_mode"], "hop1_blocked")
        h1, h2 = sim["chain"]["hop1"], sim["chain"]["hop2"]
        self.assertFalse(h1["sent"])
        self.assertIsNone(h1["actual_tx_start_us"])
        self.assertIsNone(h1["actual_tx_end_us"])
        self.assertFalse(h2["received"])
        self.assertFalse(h2["sent"])
        self.assertIsNone(h2["actual_tx_start_us"])
        p1, p2 = sim["ports"]
        self.assertEqual(p1["control"]["status"], "blocked_window")
        self.assertEqual(p2["control"]["status"], "not_received")
        self.assertFalse(p2["control"]["received"])
        self.assertFalse(p2["control"]["sent"])
        self.assertEqual(sim["failure"]["send_status"], "hop1_blocked")
        self.assertFalse(sim["failure"]["hop2_received"])
        kinds2 = [s["kind"] for s in p2["segments"]]
        self.assertNotIn("control", kinds2)
        self.assertNotIn("control", [s["kind"] for s in p1["segments"]])

    def test_late_but_both_hops_sent_keeps_real_timeline(self):
        # t2=240：窗 [240,300]，两跳都能在窗内发完，仅端到端迟到（250.24 > 250）
        cfg = default_cfg()
        sim = simulate(cfg, 240)
        self.assertFalse(sim["feasible"])
        self.assertEqual(sim["chain"]["fail_mode"], "late")
        self.assertTrue(sim["chain"]["hop1"]["sent"])
        self.assertTrue(sim["chain"]["hop2"]["sent"])
        self.assertAlmostEqual(sim["chain"]["hop2"]["actual_tx_start_us"], 240)
        self.assertAlmostEqual(sim["chain"]["hop2"]["actual_tx_end_us"], 250.24)
        self.assertAlmostEqual(sim["chain"]["actual_completion_us"], 250.24)
        self.assertGreater(sim["chain"]["actual_completion_us"],
                           sim["chain"]["e2e_deadline_us"])
        kinds = [s["kind"] for p in sim["ports"] for s in p["segments"]]
        self.assertEqual(kinds.count("control"), 2)
        f = sim["failure"]
        self.assertEqual(f["timeout_kind"], "deadline")
        self.assertTrue(f["sent"])
        self.assertEqual(f["window_overrun_us"], 0)
        self.assertIn("超过端到端时限", "；".join(f["reasons"]))

    def test_ordinary_schedule_unchanged_by_control_block(self):
        # 控制帧未发出不改变普通帧原有排队规则（仍只在控制窗外发送）。
        cfg = default_cfg()
        ok = simulate(cfg, 190)
        blocked = simulate(cfg, 142)
        for ok_port, bad_port in zip(ok["ports"], blocked["ports"]):
            if ok_port["port"] == 1:
                # 第一口窗同为 [180,220]，普通帧时序完全一致
                self.assertEqual(ok_port["ordinary"], bad_port["ordinary"])
            else:
                # 第二口窗 [142,202] 比 [190,250] 提前，保护带仍在窗沿生效
                for o in bad_port["ordinary"]:
                    if o["status"] != "sent":
                        continue
                    ws = bad_port["window"]["start_us"]
                    we = bad_port["window"]["end_us"]
                    self.assertTrue(o["end_us"] <= ws + 1e-9
                                    or o["start_us"] >= we - 1e-9)


    def test_window_outside_period_rejected(self):
        with self.assertRaises(ConfigError) as cm:
            parse_config({**DEFAULT_CONFIG, "w1_start_us": 990, "w1_width_us": 40})
        self.assertEqual(cm.exception.field, "w1_width_us")

    def test_bad_rate_rejected(self):
        with self.assertRaises(ConfigError):
            parse_config({**DEFAULT_CONFIG, "rate1_mbps": 0})

    def test_non_integer_t2_rejected_by_simulate(self):
        cfg = default_cfg()
        with self.assertRaises(ConfigError):
            simulate(cfg, 1000)  # 1000+60 > 1000
        with self.assertRaises(ConfigError):
            simulate(cfg, -1)

    def test_decimal_rate_supported(self):
        cfg = parse_config({**DEFAULT_CONFIG, "rate2_mbps": "100.5"})
        self.assertEqual(cfg.rate2, Fraction("100.5"))


class RandomizedConsistencyTests(unittest.TestCase):
    def test_solve_and_simulate_agree_across_configs(self):
        import random
        rng = random.Random(20261206)
        for _ in range(40):
            T = rng.choice([100, 200, 500, 1000, 2000])
            w1s = rng.randint(0, T - 10)
            w1w = rng.randint(1, min(120, T - w1s))
            w2w = rng.randint(1, min(120, T))
            d = rng.choice([T // 2, T, int(T * 1.5), 50, 250, 1000])
            cfg = parse_config({
                "rate1_mbps": rng.choice([10, 50, 100, 1000]),
                "rate2_mbps": rng.choice([10, 50, 100, 1000]),
                "period_us": T, "w1_start_us": w1s, "w1_width_us": w1w,
                "w2_width_us": w2w, "deadline_us": d,
            })
            r = solve(cfg)
            if r["feasible_count"] > 0:
                rec = r["recommended_t2_us"]
                self.assertTrue(r["rehearsal"]["feasible"])
                # 区间端点与内部若干时刻与单次演练一致
                for t in [r["feasible_ranges"][0][0], r["feasible_ranges"][0][1], rec]:
                    self.assertTrue(simulate(cfg, t)["feasible"])
            else:
                self.assertIsNotNone(r["failure"])
                self.assertFalse(r["rehearsal"]["feasible"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
