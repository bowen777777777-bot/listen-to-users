"""听见用户：单机课程原型。启动：python run.py"""
import io
import json
import math
import os
import sqlite3
import threading
import time
import uuid
from datetime import datetime, timezone, timedelta
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from flask import Flask, jsonify, render_template, request, send_file
from werkzeug.exceptions import HTTPException

from engine import read_table, rule_analyze, validate_batch, validate_result, make_csv
from prompts import TOPICS, SENTIMENTS, SYSTEM_PROMPT
from storage import connect, initialize, unpack

ROOT = Path(__file__).resolve().parent


def now():
    return datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds")


def load_env():
    path = ROOT / ".env"
    if path.exists():
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            if "=" in line and not line.strip().startswith("#"):
                key, value = line.split("=", 1)
                os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def call_model(records, key, model):
    payload = {"model": model, "temperature": 0, "max_tokens": 4096,
               "thinking": {"type": "disabled"}, "response_format": {"type": "json_object"},
               "messages": [{"role": "system", "content": SYSTEM_PROMPT + "\n允许主题：" + "、".join(TOPICS)},
                            {"role": "user", "content": json.dumps({"comments": [{"id": r["id"], "content": r["content"]} for r in records]}, ensure_ascii=False)}]}
    req = Request("https://api.deepseek.com/chat/completions", data=json.dumps(payload).encode(),
                  headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"})
    try:
        with urlopen(req, timeout=35) as response:
            data = json.load(response)
    except HTTPError as exc:
        raise ValueError({401: "密钥无效，请检查.env配置。", 402: "模型账户余额不足。", 429: "调用过于频繁，请稍后重试。"}.get(exc.code, "模型服务暂时不可用，请稍后重试。")) from None
    except (URLError, TimeoutError, OSError):
        raise ValueError("连接模型失败或超时，已保留现有结果，可稍后重试。") from None
    try:
        result = validate_batch(json.loads(data["choices"][0]["message"]["content"]), records)
        usage = data.get("usage", {})
        tokens = (int(usage.get("prompt_tokens", 0)), int(usage.get("completion_tokens", 0)))
        if min(tokens) < 0:
            raise ValueError("模型用量数据无效。")
        return result, tokens
    except (KeyError, IndexError, TypeError, json.JSONDecodeError):
        raise ValueError("模型输出格式错误，本组评论可重试。") from None


def create_app(db_path=None, testing=False):
    load_env()
    budget_limit = float(os.getenv("LLM_BUDGET_CNY", "50"))
    if not math.isfinite(budget_limit) or not 0 <= budget_limit <= 50:
        raise ValueError("LLM_BUDGET_CNY必须在0至50元之间。")
    app = Flask(__name__)
    app.config.update(MAX_CONTENT_LENGTH=10 * 1024 * 1024, TESTING=testing)
    path = Path(db_path) if db_path else ROOT / "data" / "feedback.sqlite"
    path.parent.mkdir(parents=True, exist_ok=True)
    initialize(path)
    app.config["DB_PATH"] = path
    # 进程内同时只允许运行一个分析任务，批次的 running 状态同时写入 SQLite 供页面读取。
    work_lock = threading.Lock()

    def db():
        return connect(path)

    def require_batch(conn, batch_id):
        row = conn.execute("SELECT * FROM batches WHERE id=?", (batch_id,)).fetchone()
        if row is None:
            raise ValueError("找不到这个批次，请重新选择。")
        return unpack(row)

    def audit(conn, batch_id, action, details):
        conn.execute("INSERT INTO audit(batch_id,created,action,details) VALUES(?,?,?,?)", (batch_id, now(), action, json.dumps(details, ensure_ascii=False)))

    @app.before_request
    def local_guard():
        if request.host.split(":")[0] not in ("127.0.0.1", "localhost", "[::1]"):
            return jsonify(error="这是本机原型，请使用127.0.0.1访问。"), 403
        if request.method in ("POST", "PATCH", "DELETE") and request.headers.get("X-App-Request") != "listen-user":
            return jsonify(error="请求来源无效，请从本工具页面操作。"), 403
        if request.is_json and not isinstance(request.get_json(silent=True), dict):
            return jsonify(error="请求内容必须是JSON对象。"), 400

    @app.after_request
    def headers(response):
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Cache-Control"] = "no-store"
        response.headers["Content-Security-Policy"] = "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
        return response

    @app.errorhandler(ValueError)
    def bad_input(exc):
        return jsonify(error=str(exc)), 400

    @app.errorhandler(HTTPException)
    def http_error(exc):
        return jsonify(error="文件超过10MB。" if exc.code == 413 else "请求地址、方法或内容无效。"), exc.code

    @app.errorhandler(Exception)
    def unexpected(exc):
        app.logger.error("request_failed type=%s", type(exc).__name__)
        return jsonify(error="操作未完成，现有数据已保留，请重试。"), 500

    @app.get("/")
    def home():
        return render_template("index.html")

    @app.get("/api/config")
    def config():
        with db() as conn:
            budget = conn.execute("SELECT COALESCE(SUM(reserved),0),COALESCE(SUM(estimated),0),COUNT(*) FROM calls").fetchone()
        return jsonify(topics=TOPICS, sentiments=SENTIMENTS, model=os.getenv("LLM_MODEL", "deepseek-flash"),
                       configured=bool(os.getenv("DEEPSEEK_API_KEY")), budget_limit=float(os.getenv("LLM_BUDGET_CNY", "50")),
                       budget_reserved=budget[0], estimated_cny=round(budget[1], 4), calls=budget[2])

    def import_data(filename, blob, provenance):
        records, counts, rejected = read_table(filename, blob)
        if not records:
            raise ValueError("没有有效评论。空白、重复或过长内容请检查后再导入。")
        batch_id = uuid.uuid4().hex[:12]
        with db() as conn:
            conn.execute("INSERT INTO batches(id,name,created,provenance,counts,rejected) VALUES(?,?,?,?,?,?)",
                         (batch_id, Path(filename).name[:100], now(), provenance, json.dumps(counts), json.dumps(rejected, ensure_ascii=False)))
            for i, record in enumerate(records, 1):
                conn.execute("INSERT INTO comments(id,batch_id,content,source_id,date,source,url,rating,row_number) VALUES(?,?,?,?,?,?,?,?,?)",
                             (f"{batch_id}-{i:04}", batch_id, record["content"], record["source_id"], record["date"], record["source"], record["url"], record["rating"], record["row_number"]))
            audit(conn, batch_id, "import", {"counts": counts, "provenance": provenance})
        return jsonify(id=batch_id, counts=counts)

    @app.post("/api/import")
    def upload():
        file = request.files.get("file")
        if not file or not file.filename:
            raise ValueError("请先选择评论表格。")
        provenance = request.form.get("provenance", "user_unverified")
        if provenance not in ("user_unverified", "synthetic", "public_declared"):
            raise ValueError("请选择有效的数据来源类型。")
        return import_data(file.filename, file.read(), provenance)

    @app.post("/api/demo")
    def demo():
        return import_data("模拟评论-仅供演示.csv", (ROOT / "sample_data" / "demo_comments.csv").read_bytes(), "synthetic")

    @app.get("/api/template")
    def template():
        return send_file(io.BytesIO(make_csv(["编号", "评论内容", "日期", "来源", "来源链接", "评分"], [])), download_name="评论采集模板.csv", as_attachment=True, mimetype="text/csv")

    @app.get("/api/batches")
    def batches():
        with db() as conn:
            rows = [unpack(r) for r in conn.execute("SELECT * FROM batches ORDER BY created DESC,rowid DESC")]
        return jsonify(rows)

    def snapshot(batch_id):
        with db() as conn:
            batch = require_batch(conn, batch_id)
            comments = [unpack(r) for r in conn.execute("SELECT * FROM comments WHERE batch_id=? ORDER BY row_number", (batch_id,))]
            overrides = {r["topic"]: dict(r) for r in conn.execute("SELECT * FROM priorities WHERE batch_id=?", (batch_id,))}
            calls = [dict(r) for r in conn.execute("SELECT * FROM calls WHERE batch_id=? ORDER BY id", (batch_id,))]
        issues = []
        completed = [r for r in comments if r["status"] in ("analyzed", "reviewed")]
        for topic in TOPICS:
            matched = [r for r in completed if topic in r["topics"] and r["sentiment"] == "负面"]
            if not matched:
                continue
            severity = sum(r["severity"] for r in matched) / len(matched)
            score = round(len(matched) * severity, 2)
            auto = "P0" if score >= 12 else "P1" if score >= 5 else "P2"
            if topic in ("待确认", "其他"):
                auto = "待评估"
            override = overrides.get(topic, {})
            issues.append(dict(topic=topic, count=len(matched), share=round(len(matched) / max(len(completed), 1) * 100, 1),
                               severity=round(severity, 2), score=score, suggested_priority=auto,
                               priority=override.get("priority", auto), note=override.get("note", ""), effort=override.get("effort", "待评估"),
                               manual=bool(override), ids=[r["id"] for r in matched]))
        priority_order = {"P0": 0, "P1": 1, "P2": 2, "待评估": 3}
        issues.sort(key=lambda x: (priority_order[x["priority"]], -x["score"]))
        stats = {s: sum(r["status"] == s for r in comments) for s in ("pending", "analyzing", "analyzed", "reviewed", "failed")}
        stats["completed"] = len(completed)
        return dict(batch=batch, comments=comments, issues=issues, stats=stats, calls=calls)

    @app.get("/api/batches/<batch_id>")
    def detail(batch_id):
        return jsonify(snapshot(batch_id))

    def run_analysis(batch_id, mode):
        started = time.monotonic()
        fatal = ""
        try:
            with db() as conn:
                # 重试只取待处理和失败的评论，保留已完成的分类及人工核实结果。
                records = [dict(r) for r in conn.execute("SELECT * FROM comments WHERE batch_id=? AND status IN ('pending','failed') ORDER BY row_number", (batch_id,))]
            for offset in range(0, len(records), 5):
                group = records[offset:offset + 5]
                call_id = None
                group_start = time.monotonic()
                try:
                    with db() as conn:
                        # 逐组记录处理中状态，供进度查询和重启时定位中断的一组。
                        for r in group:
                            conn.execute("UPDATE comments SET status='analyzing',method=?,error='' WHERE id=?", (mode, r["id"]))
                    if mode == "llm":
                        with db() as conn:
                            # 先取得写入权，再在同一事务内读取累计预留并登记本次 1 元预留。
                            conn.execute("BEGIN IMMEDIATE")
                            used = conn.execute("SELECT COALESCE(SUM(reserved),0) FROM calls").fetchone()[0]
                            if used + 1 > float(os.getenv("LLM_BUDGET_CNY", "50")):
                                raise ValueError("已达到本地调用预算预留上限，请检查费用后再继续。")
                            call_id = conn.execute("INSERT INTO calls(batch_id,created,reserved,model) VALUES(?,?,1,?)", (batch_id, now(), os.getenv("LLM_MODEL", "deepseek-flash"))).lastrowid
                        # 提交预留后再调用模型，等待网络响应期间 SQLite 可以继续处理读写。
                        values, tokens = call_model(group, os.environ["DEEPSEEK_API_KEY"], os.getenv("LLM_MODEL", "deepseek-flash"))
                        with db() as conn:
                            # 人民币估算按美元峰时单价及8元/美元假设计算，不是服务商账单。
                            estimate = (tokens[0] * .3 + tokens[1] * 1.2) / 1_000_000 * 8
                            conn.execute("UPDATE calls SET prompt_tokens=?,completion_tokens=?,estimated=?,status='success' WHERE id=?", (*tokens, estimate, call_id))
                    else:
                        values = {r["id"]: validate_result(rule_analyze(r), r) for r in group}
                    with db() as conn:
                        # 同组分类统一提交，original 留给后续评测对照自动结果。
                        for r in group:
                            v = values[r["id"]]
                            conn.execute("UPDATE comments SET status='analyzed',method=?,topics=?,sentiment=?,severity=?,evidence=?,reason=?,original=?,error='',elapsed=? WHERE id=?",
                                         (mode, json.dumps(v["topics"], ensure_ascii=False), v["sentiment"], v["severity"], v["evidence"], v["reason"], json.dumps(v, ensure_ascii=False), round(time.monotonic() - group_start, 3), r["id"]))
                except Exception as exc:
                    message = str(exc) if isinstance(exc, ValueError) else "本组分析未完成，请重试。"
                    with db() as conn:
                        for r in group:
                            conn.execute("UPDATE comments SET status='failed',error=? WHERE id=?", (message, r["id"]))
                        if call_id:
                            # 请求失败时仍保留预留，服务商可能已经收到并计费。
                            conn.execute("UPDATE calls SET status='failed' WHERE id=?", (call_id,))
                    # 服务异常后暂停，避免批量消耗额度。尚未开始的评论继续保持pending。
                    fatal = message
                    break
        except Exception:
            fatal = "任务中断，已完成的结果保留。请重试。"
        finally:
            with db() as conn:
                # 整理仍在处理中的记录，使其可重试，并结束该批次的运行状态。
                conn.execute("UPDATE comments SET status='failed',error='任务中断，可重试。' WHERE batch_id=? AND status='analyzing'", (batch_id,))
                conn.execute("UPDATE batches SET running=0,message=? WHERE id=?", (fatal or "分析完成。请核实分类和优先级。", batch_id))
                audit(conn, batch_id, "analysis", {"mode": mode, "seconds": round(time.monotonic() - started, 3), "error": fatal})
            work_lock.release()

    @app.post("/api/batches/<batch_id>/analyze")
    def analyze(batch_id):
        body = request.get_json() or {}
        mode = body.get("mode", "rule")
        if mode not in ("rule", "llm"):
            raise ValueError("分析方式无效。")
        if mode == "llm" and not os.getenv("DEEPSEEK_API_KEY"):
            raise ValueError("尚未配置模型密钥。请填写.env并重启，或选择规则演示。")
        if not work_lock.acquire(blocking=False):
            return jsonify(error="已有分析任务运行，请等待完成。"), 409
        try:
            with db() as conn:
                require_batch(conn, batch_id)
                if not conn.execute("SELECT 1 FROM comments WHERE batch_id=? AND status IN ('pending','failed')", (batch_id,)).fetchone():
                    raise ValueError("没有待处理评论。已完成的评论不会重复计费；切换分析方式请新建批次。")
                conn.execute("UPDATE batches SET running=1,message='正在处理…',mode=? WHERE id=?", (mode, batch_id))
            # 后台线程启动前已提交运行状态，HTTP 请求可以立即返回并由页面轮询。
            threading.Thread(target=run_analysis, args=(batch_id, mode), daemon=True).start()
        except Exception:
            work_lock.release()
            raise
        return jsonify(started=True), 202

    @app.patch("/api/comments/<comment_id>")
    def edit_comment(comment_id):
        body = request.get_json() or {}
        with db() as conn:
            # 在同一写事务中检查批次运行状态、更新人工判断并记审计记录。
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM comments WHERE id=?", (comment_id,)).fetchone()
            if row is None:
                raise ValueError("评论不存在。")
            row = dict(row)
            if require_batch(conn, row["batch_id"])["running"]:
                return jsonify(error="分析运行期间请稍后再修改。"), 409
            if row["status"] not in ("analyzed", "reviewed"):
                raise ValueError("请先完成分析，再人工核实。")
            note = body.get("reviewer_note", "")
            if not isinstance(note, str) or not note.strip() or len(note) > 500:
                raise ValueError("请填写500字以内的核实说明。")
            v = validate_result({**body, "id": comment_id}, row)
            conn.execute("UPDATE comments SET status='reviewed',topics=?,sentiment=?,severity=?,evidence=?,reason=?,reviewer_note=? WHERE id=?",
                         (json.dumps(v["topics"], ensure_ascii=False), v["sentiment"], v["severity"], v["evidence"], v["reason"], note, comment_id))
            audit(conn, row["batch_id"], "review_comment", {"id": comment_id, "before": {k: row[k] for k in ("topics", "sentiment", "severity", "evidence")}, "after": v, "note": note})
        return jsonify(saved=True)

    @app.patch("/api/batches/<batch_id>/priority")
    def priority(batch_id):
        body = request.get_json() or {}
        topic, value, note, effort = (body.get(k, "") for k in ("topic", "priority", "note", "effort"))
        if topic not in TOPICS or value not in ("P0", "P1", "P2", "待评估") or effort not in ("低", "中", "高", "待评估"):
            raise ValueError("主题、优先级或成本估计无效。")
        if not isinstance(note, str) or not note.strip() or len(note) > 500:
            raise ValueError("请填写500字以内的排序依据。")
        with db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            if require_batch(conn, batch_id)["running"]:
                return jsonify(error="分析运行期间请稍后再排序。"), 409
            existing = [unpack(r) for r in conn.execute("SELECT topics FROM comments WHERE batch_id=? AND status IN ('analyzed','reviewed')", (batch_id,))]
            if not any(topic in r["topics"] for r in existing):
                raise ValueError("这个主题尚无已分析评论。")
            conn.execute("INSERT OR REPLACE INTO priorities VALUES(?,?,?,?,?)", (batch_id, topic, value, note, effort))
            audit(conn, batch_id, "priority", body)
        return jsonify(saved=True)

    @app.get("/api/batches/<batch_id>/export/<kind>")
    def export(batch_id, kind):
        data = snapshot(batch_id)
        if kind == "csv":
            headers_ = ["评论编号", "原文", "主题", "情绪", "影响程度", "引用", "分类依据", "状态", "分析方式", "核实说明", "原始编号", "来源", "来源链接", "日期", "数据性质"]
            rows = [[r["id"], r["content"], "/".join(r["topics"]), r["sentiment"], r["severity"], r["evidence"], r["reason"], r["status"], r["method"], r["reviewer_note"], r["source_id"], r["source"], r["url"], r["date"], data["batch"]["provenance"]] for r in data["comments"]]
            payload, mime, name = make_csv(headers_, rows), "text/csv", "评论分析明细.csv"
        elif kind == "json":
            with db() as conn:
                data["audit"] = [dict(r) for r in conn.execute("SELECT * FROM audit WHERE batch_id=? ORDER BY id", (batch_id,))]
            payload, mime, name = json.dumps(data, ensure_ascii=False, indent=2).encode(), "application/json", "分析记录与审计.json"
        elif kind == "html":
            payload, mime, name = render_template("report.html", **data).encode(), "text/html", "用户反馈分析简报.html"
        else:
            raise ValueError("导出格式无效。")
        return send_file(io.BytesIO(payload), as_attachment=True, download_name=name, mimetype=mime)

    return app


if __name__ == "__main__":
    create_app().run(host="127.0.0.1", port=5050, debug=False)
