import csv
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / ".packages"))
sys.path.insert(0, str(ROOT))
from app import create_app, call_model
from engine import read_table, rule_analyze, validate_result, validate_batch, make_csv
from storage import connect

HEADERS = {"X-App-Request": "listen-user"}


def table(rows, headers=("评论内容", "来源链接")):
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(headers)
    writer.writerows(rows)
    return out.getvalue().encode("utf-8-sig")


class ImportTests(unittest.TestCase):
    def test_accounting_normalization_and_long(self):
        records, counts, rejected = read_table("a.csv", table([["搜索不好用", "https://example.com"], ["搜索不好用", ""], [" ", ""], ["字" * 2001, ""], ["ＡＢＣ", ""], ["ABC", ""]]))
        self.assertEqual(counts, {"raw": 6, "valid": 2, "blank": 1, "duplicate": 2, "invalid": 1})
        self.assertEqual(len(rejected), 4)
        self.assertEqual(records[0]["row_number"], 2)

    def test_missing_column(self):
        with self.assertRaisesRegex(ValueError, "缺少"):
            read_table("a.csv", b"name\na\n")

    def test_duplicate_column(self):
        with self.assertRaisesRegex(ValueError, "多列"):
            read_table("a.csv", table([["a", "b"]], ("正文", "评论")))

    def test_empty_file(self):
        with self.assertRaises(ValueError):
            read_table("a.csv", b"")

    def test_gbk_and_unsafe_link(self):
        blob = "评论内容,来源链接\n好用,javascript:alert(1)\n".encode("gb18030")
        self.assertEqual(read_table("a.csv", blob)[0][0]["url"], "")

    def test_limit(self):
        with self.assertRaisesRegex(ValueError, "1000"):
            read_table("a.csv", table([[str(i), ""] for i in range(1001)]))

    def test_xlsx(self):
        from openpyxl import Workbook
        book = Workbook()
        book.active.append(["评论内容", "日期"])
        book.active.append(["搜索很好用", "2026-11-18"])
        out = io.BytesIO()
        book.save(out)
        self.assertEqual(read_table("a.xlsx", out.getvalue())[1]["valid"], 1)

    def test_csv_formula_escape(self):
        text = make_csv(["正文"], [["=HYPERLINK(1)"], [" +SUM(1)"], ["正常"]]).decode("utf-8-sig")
        self.assertIn("'=HYPERLINK", text)
        self.assertIn("' +SUM", text)


class ValidationTests(unittest.TestCase):
    def setUp(self):
        self.record = {"id": "1", "content": "搜索不到内容，播放经常卡顿。"}
        self.item = rule_analyze(self.record)

    def test_multitopic(self):
        self.assertEqual(set(self.item["topics"]), {"搜索体验", "播放体验"})

    def test_fabricated_evidence(self):
        with self.assertRaisesRegex(ValueError, "引用"):
            validate_result({**self.item, "evidence": "所有用户都不满意"}, self.record)

    def test_invalid_severity_and_topic(self):
        for v in [{"severity": True}, {"severity": 4}, {"topics": ["模型编造主题"]}, {"topics": []}]:
            with self.assertRaises(ValueError):
                validate_result({**self.item, **v}, self.record)

    def test_missing_and_duplicate_ids(self):
        for items in [[], [self.item, self.item], [{**self.item, "id": "2"}]]:
            with self.assertRaises(ValueError):
                validate_batch({"items": items}, [self.record])


class AppTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "test.sqlite"
        self.app = create_app(self.path, testing=True)
        self.client = self.app.test_client()

    def tearDown(self):
        self.tmp.cleanup()

    def upload(self, rows=None):
        response = self.client.post("/api/import", headers=HEADERS, data={"file": (io.BytesIO(table(rows or [["搜索不到内容，播放卡顿", ""], ["推荐很准确", ""]])), "test.csv"), "provenance": "synthetic"})
        self.assertEqual(response.status_code, 200, response.json)
        return response.json["id"]

    def wait(self, batch):
        for _ in range(300):
            data = self.client.get(f"/api/batches/{batch}").json
            if not data["batch"]["running"]:
                return data
            time.sleep(.01)
        self.fail("任务没有完成")

    def analyze(self, batch, mode="rule"):
        response = self.client.post(f"/api/batches/{batch}/analyze", headers=HEADERS, json={"mode": mode})
        self.assertEqual(response.status_code, 202, response.json)
        return self.wait(batch)

    def test_home_and_security(self):
        self.assertEqual(self.client.get("/").status_code, 200)
        self.assertEqual(self.client.post("/api/demo").status_code, 403)
        self.assertEqual(self.client.get("/", headers={"Host": "attacker.example"}).status_code, 403)
        self.assertEqual(self.client.post("/api/demo", headers=HEADERS, json=[]).status_code, 400)

    def test_demo_counts(self):
        result = self.client.post("/api/demo", headers=HEADERS).json
        self.assertEqual(result["counts"], {"raw": 39, "valid": 36, "duplicate": 2, "blank": 1, "invalid": 0})

    def test_review_updates_exports_and_audit(self):
        batch = self.upload()
        data = self.analyze(batch)
        record = data["comments"][0]
        original = record["original"]
        body = {"topics": ["其他"], "sentiment": "中性", "severity": 1, "evidence": record["content"], "reason": "重新核实", "reviewer_note": "测试修改"}
        response = self.client.patch(f"/api/comments/{record['id']}", headers=HEADERS, json=body)
        self.assertEqual(response.status_code, 200)
        data = self.client.get(f"/api/batches/{batch}/export/json").json
        self.assertEqual(data["stats"]["reviewed"], 1)
        self.assertEqual(data["comments"][0]["original"], original)
        self.assertNotIn("搜索体验", [i["topic"] for i in data["issues"]])
        self.assertTrue(any(a["action"] == "review_comment" for a in data["audit"]))
        self.assertIn("测试修改", self.client.get(f"/api/batches/{batch}/export/csv").data.decode("utf-8-sig"))

    def test_priority_sync(self):
        batch = self.upload()
        self.analyze(batch)
        response = self.client.patch(f"/api/batches/{batch}/priority", headers=HEADERS, json={"topic": "搜索体验", "priority": "P0", "note": "核心任务受阻，需要进一步访谈", "effort": "待评估"})
        self.assertEqual(response.status_code, 200)
        report = self.client.get(f"/api/batches/{batch}/export/html").data.decode()
        self.assertIn("核心任务受阻，需要进一步访谈", report)
        self.assertIn("模拟数据", report)

    def test_no_key_no_spend(self):
        batch = self.upload()
        with patch.dict(os.environ, {"DEEPSEEK_API_KEY": ""}):
            response = self.client.post(f"/api/batches/{batch}/analyze", headers=HEADERS, json={"mode": "llm"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.client.get("/api/config").json["calls"], 0)

    def test_positive_not_prioritized_as_problem(self):
        batch = self.upload([["推荐很准确", ""], ["搜索好用", ""]])
        data = self.analyze(batch)
        self.assertEqual(data["issues"], [])
        self.assertEqual(data["stats"]["completed"], 2)

    def test_model_failure_retry_only_unfinished(self):
        batch = self.upload([[f"搜索问题{i}", ""] for i in range(7)])
        with patch.dict(os.environ, {"DEEPSEEK_API_KEY": "test"}), patch("app.call_model", side_effect=ValueError("连接失败")):
            data = self.analyze(batch, "llm")
        self.assertEqual(data["stats"]["failed"], 5)
        self.assertEqual(data["stats"]["pending"], 2)
        self.assertEqual(self.client.get("/api/config").json["budget_reserved"], 1)
        calls = []
        def fake(records, *args):
            calls.extend(r["id"] for r in records)
            return {r["id"]: validate_result(rule_analyze(r), r) for r in records}, (300, 100)
        with patch.dict(os.environ, {"DEEPSEEK_API_KEY": "test"}), patch("app.call_model", side_effect=fake):
            data = self.analyze(batch, "llm")
        self.assertEqual(len(calls), 7)
        self.assertEqual(data["stats"]["completed"], 7)
        response = self.client.post(f"/api/batches/{batch}/analyze", headers=HEADERS, json={"mode": "rule"})
        self.assertEqual(response.status_code, 400)

    def test_budget_stops_before_network(self):
        batch = self.upload()
        with patch.dict(os.environ, {"DEEPSEEK_API_KEY": "test", "LLM_BUDGET_CNY": "0"}), patch("app.call_model") as mocked:
            data = self.analyze(batch, "llm")
        mocked.assert_not_called()
        self.assertEqual(data["stats"]["failed"], 2)

    def test_concurrent_start_and_review_blocked(self):
        batch = self.upload()
        entered, release = threading.Event(), threading.Event()
        def slow(records, *args):
            entered.set()
            release.wait(3)
            return {r["id"]: validate_result(rule_analyze(r), r) for r in records}, (300, 100)
        with patch.dict(os.environ, {"DEEPSEEK_API_KEY": "test"}), patch("app.call_model", side_effect=slow):
            self.client.post(f"/api/batches/{batch}/analyze", headers=HEADERS, json={"mode": "llm"})
            self.assertTrue(entered.wait(2))
            duplicate = self.client.post(f"/api/batches/{batch}/analyze", headers=HEADERS, json={"mode": "llm"})
            self.assertEqual(duplicate.status_code, 409)
            data = self.client.get(f"/api/batches/{batch}").json
            blocked = self.client.patch(f"/api/comments/{data['comments'][0]['id']}", headers=HEADERS, json={})
            self.assertEqual(blocked.status_code, 409)
            release.set()
            self.wait(batch)

    def test_html_escaping(self):
        batch = self.upload([["<script>alert(1)</script> 搜索不好用", "javascript:alert(1)"]])
        self.analyze(batch)
        report = self.client.get(f"/api/batches/{batch}/export/html").data.decode()
        self.assertNotIn("<script>alert(1)</script>", report)
        self.assertIn("&lt;script&gt;", report)

    def test_restart_preserves_and_recovers(self):
        batch = self.upload()
        data = self.analyze(batch)
        with connect(self.path) as conn:
            conn.execute("UPDATE batches SET running=1 WHERE id=?", (batch,))
        restarted = create_app(self.path, testing=True).test_client()
        self.assertEqual(restarted.get(f"/api/batches/{batch}").json["stats"]["completed"], data["stats"]["completed"])
        self.assertEqual(restarted.get(f"/api/batches/{batch}").json["batch"]["running"], 0)

    def test_invalid_payload_does_not_corrupt(self):
        batch = self.upload()
        data = self.analyze(batch)
        row = data["comments"][0]
        response = self.client.patch(f"/api/comments/{row['id']}", headers=HEADERS, json={"topics": ["其他"], "sentiment": "中性", "severity": 1, "evidence": "伪造引用", "reason": "核实", "reviewer_note": "测试"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.client.get(f"/api/batches/{batch}").json["comments"][0]["original"], row["original"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
