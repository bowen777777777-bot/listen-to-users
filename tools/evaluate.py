"""冻结人工标签后评测原始AI结果。使用说明见README。"""
import argparse
import csv
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from prompts import TOPICS, SENTIMENTS


def evaluate(export_path, gold_path, allow_synthetic=False):
    data = json.loads(Path(export_path).read_text(encoding="utf-8-sig"))
    if data["batch"]["provenance"] != "public_declared" and not allow_synthetic:
        raise ValueError("请先使用有来源记录的公开评价。模拟/未核实数据不得作为真实效果证明。")
    records = {r["id"]: r for r in data["comments"]}
    with Path(gold_path).open(encoding="utf-8-sig", newline="") as stream:
        labels = list(csv.DictReader(stream))
    if not labels:
        raise ValueError("人工标注表为空，不能计算效果。")
    seen, tests, tune = set(), [], []
    for row in labels:
        key = row.get("id", "")
        if key in seen:
            raise ValueError("标注表存在重复评论编号。")
        seen.add(key)
        if key not in records or row.get("content") != records[key]["content"]:
            raise ValueError("标注编号或原文与导出不一致。")
        if row.get("split") not in ("tune", "test") or row.get("label_status") != "confirmed":
            raise ValueError("请确认每行人工标签，并设置split为tune或test。")
        topics = row.get("topics", "").split("/")
        if not topics or any(t not in TOPICS for t in topics) or row.get("sentiment") not in SENTIMENTS or row.get("severity") not in ("1", "2", "3"):
            raise ValueError("人工标签存在无效主题、情绪或影响程度。")
        (tests if row["split"] == "test" else tune).append(row)
    if len(tests) < 20 or len(tune) < 10:
        raise ValueError("请至少标注10条调优集和20条独立测试集。")
    if set(r["content"].strip() for r in tune) & set(r["content"].strip() for r in tests):
        raise ValueError("调优集和测试集包含相同原文，请重新划分。")
    matched, sentiments, evidence, failed = 0, 0, 0, 0
    for gold in tests:
        record = records[gold["id"]]
        if record["method"] not in ("", "llm") or data["batch"]["mode"] != "llm":
            raise ValueError("测试集包含非AI分析结果，不能当作模型评测。")
        # 用首次AI结果评测，避免人工修改把准确率变为100%。失败计入分母。
        if not record["original"]:
            failed += 1
            continue
        predicted = json.loads(record["original"])
        matched += set(predicted["topics"]) == set(gold["topics"].split("/"))
        sentiments += predicted["sentiment"] == gold["sentiment"]
        evidence += bool(predicted["evidence"]) and predicted["evidence"] in record["content"]
    n = len(tests)
    return {"data_kind": data["batch"]["provenance"], "test_size": n, "tune_size": len(tune), "topic_exact_match": round(matched / n, 4),
            "sentiment_match": round(sentiments / n, 4), "evidence_valid": round(evidence / n, 4), "failed": failed,
            "target_topic_match": .8, "target_met": matched / n >= .8, "limitation": "小样本离线检查，不代表全体用户；需人工核实标签和原文来源。"}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--export", required=True)
    parser.add_argument("--gold", required=True)
    parser.add_argument("--out", default="output/真实模型评测结果.json")
    parser.add_argument("--allow-synthetic", action="store_true", help="仅用于检查评测程序，不可作为真实效果")
    args = parser.parse_args()
    try:
        result = evaluate(args.export, args.gold, args.allow_synthetic)
    except (ValueError, KeyError) as exc:
        parser.exit(1, f"评测未执行：{exc}\n")
    target = Path(args.out)
    target.parent.mkdir(exist_ok=True, parents=True)
    target.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
