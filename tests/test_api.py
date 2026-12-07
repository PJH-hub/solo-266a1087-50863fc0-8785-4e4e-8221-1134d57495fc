"""Flask HTTP 层测试：页面、默认参数、求解、单次演练与错误处理。"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import create_app  # noqa: E402
from app.traffic import DEFAULT_CONFIG  # noqa: E402


class ApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = create_app()
        cls.client = cls.app.test_client()

    def test_health(self):
        resp = self.client.get("/api/health")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()["status"], "ok")

    def test_index_page_renders(self):
        resp = self.client.get("/")
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        self.assertIn("两跳错窗试配台", html)
        self.assertIn("/static/js/app.js", html)

    def test_defaults_endpoint(self):
        resp = self.client.get("/api/defaults")
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertEqual(data["config"]["period_us"], DEFAULT_CONFIG["period_us"])
        self.assertIn("ports", data["traffic"])

    def test_solve_default_happy_path(self):
        resp = self.client.post("/api/solve", json=dict(DEFAULT_CONFIG))
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        body = resp.get_json()
        self.assertTrue(body["ok"])
        r = body["result"]
        self.assertEqual(r["feasible_count"], 97)
        self.assertEqual(r["recommended_t2_us"], 190)
        sim = r["rehearsal"]
        self.assertTrue(sim["feasible"])
        self.assertEqual(len(sim["ports"]), 2)
        # 时间轴片段包含控制帧与普通帧
        kinds = [s["kind"] for p in sim["ports"] for s in p["segments"]]
        self.assertIn("control", kinds)
        self.assertIn("ordinary", kinds)

    def test_simulate_boundary_failure_identifies_ctrl_p2(self):
        payload = dict(DEFAULT_CONFIG, t2_us=142)
        resp = self.client.post("/api/simulate", json=payload)
        self.assertEqual(resp.status_code, 200)
        sim = resp.get_json()["simulation"]
        self.assertFalse(sim["feasible"])
        self.assertEqual(sim["failure"]["frame_id"], "CTRL@P2")
        self.assertAlmostEqual(sim["failure"]["window_overrun_us"], 0.48, places=5)

    def test_simulate_boundary_success(self):
        resp = self.client.post("/api/simulate", json=dict(DEFAULT_CONFIG, t2_us=143))
        sim = resp.get_json()["simulation"]
        self.assertTrue(sim["feasible"])
        self.assertIsNone(sim["failure"])

    def test_solve_no_solution_returns_diagnosis(self):
        resp = self.client.post("/api/solve", json=dict(DEFAULT_CONFIG, deadline_us=190))
        self.assertEqual(resp.status_code, 200)
        r = resp.get_json()["result"]
        self.assertEqual(r["feasible_count"], 0)
        self.assertEqual(r["failure"]["frame_id"], "CTRL@P2")
        self.assertGreater(r["failure"]["deadline_overrun_us"], 0)

    def test_validation_error_400(self):
        bad = dict(DEFAULT_CONFIG, w1_start_us=990, w1_width_us=40)
        resp = self.client.post("/api/solve", json=bad)
        self.assertEqual(resp.status_code, 400)
        data = resp.get_json()
        self.assertFalse(data["ok"])
        self.assertEqual(data["field"], "w1_width_us")

    def test_simulate_bad_t2_400(self):
        resp = self.client.post("/api/simulate",
                                json=dict(DEFAULT_CONFIG, t2_us=99999))
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.get_json()["field"], "t2_us")

    def test_form_encoded_submission(self):
        resp = self.client.post("/api/solve", data={
            "rate1_mbps": "100", "rate2_mbps": "100", "period_us": "1000",
            "w1_start_us": "180", "w1_width_us": "40", "w2_width_us": "60",
            "deadline_us": "250",
        })
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        self.assertEqual(resp.get_json()["result"]["feasible_count"], 97)

    def test_static_assets_served(self):
        js = self.client.get("/static/js/app.js")
        css = self.client.get("/static/css/styles.css")
        self.assertEqual(js.status_code, 200)
        self.assertEqual(css.status_code, 200)
        self.assertIn("renderGantts", js.get_data(as_text=True))


if __name__ == "__main__":
    unittest.main(verbosity=2)
