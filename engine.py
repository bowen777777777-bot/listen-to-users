"""导入、规则演示、模型结果校验。只依赖标准库和openpyxl。"""
import csv
import io
import json
import re
import unicodedata
import zipfile
from urllib.parse import urlparse

from prompts import TOPICS, SENTIMENTS

ALIASES = {
    "content": ["content", "正文", "评论", "评论内容", "评价内容"],
    "source_id": ["id", "编号", "评论编号"],
    "date": ["date", "日期", "评论日期"],
    "source": ["source", "来源"],
    "url": ["url", "链接", "来源链接"],
    "rating": ["rating", "评分"],
}


def safe_url(value):
    value = str(value or "").strip()
    parsed = urlparse(value)
    return value if parsed.scheme in ("https", "http") and parsed.netloc else ""


def read_table(filename, blob):
    if len(blob) > 10 * 1024 * 1024:
        raise ValueError("文件不能超过10MB。")
    if filename.lower().endswith(".csv"):
        try:
            text = blob.decode("utf-8-sig")
        except UnicodeDecodeError:
            try:
                text = blob.decode("gb18030")
            except UnicodeDecodeError:
                raise ValueError("CSV编码无法识别，请另存为UTF-8 CSV。")
        try:
            grid = list(csv.reader(io.StringIO(text)))
        except csv.Error:
            raise ValueError("CSV内容过长或格式损坏，请拆分后重试。") from None
    elif filename.lower().endswith(".xlsx"):
        try:
            with zipfile.ZipFile(io.BytesIO(blob)) as archive:
                if sum(x.file_size for x in archive.infolist()) > 40 * 1024 * 1024:
                    raise ValueError("表格解压后过大，请拆分上传。")
            from openpyxl import load_workbook
            workbook = load_workbook(io.BytesIO(blob), read_only=True, data_only=True)
            sheet = workbook.active
            grid = []
            for row in sheet.iter_rows(values_only=True):
                grid.append(list(row))
                if len(grid) > 1001:
                    raise ValueError("一次最多导入1000条评论。")
            workbook.close()
        except ValueError:
            raise
        except Exception:
            raise ValueError("无法读取Excel，请使用未加密的.xlsx文件。")
    else:
        raise ValueError("仅支持.csv和.xlsx文件。")
    if not grid:
        raise ValueError("文件为空，请使用带有评论内容列的表格。")
    headers = [str(x or "").strip().lower() for x in grid[0]]
    columns = {}
    for key, names in ALIASES.items():
        matches = [i for i, h in enumerate(headers) if h in names]
        if len(matches) > 1:
            raise ValueError(f"{key}存在多列，请只保留一列。")
        columns[key] = matches[0] if matches else None
    if columns["content"] is None:
        raise ValueError("缺少评论内容列。请将该列命名为‘评论内容’或content。")
    if len(grid) > 1001:
        raise ValueError("一次最多导入1000条评论。")
    accepted, rejected, seen = [], [], set()
    counts = dict(raw=len(grid) - 1, valid=0, blank=0, duplicate=0, invalid=0)
    for number, cells in enumerate(grid[1:], 2):
        record = {k: str(cells[i]).strip() if i is not None and i < len(cells) and cells[i] is not None else ""
                  for k, i in columns.items()}
        content = record["content"]
        # 用规范化文本识别同批重复，保留评论文本供人工回查和引用校验。
        normalized = re.sub(r"\s+", " ", unicodedata.normalize("NFKC", content)).strip()
        kind = "blank" if not normalized else "invalid" if len(content) > 2000 else "duplicate" if normalized in seen else None
        if kind:
            counts[kind] += 1
            rejected.append({"row": number, "type": kind, "reason": {"blank": "空评论", "invalid": "超过2000字，请人工拆分", "duplicate": "正文重复"}[kind]})
            continue
        seen.add(normalized)
        record.update(row_number=number, url=safe_url(record["url"]))
        accepted.append(record)
    counts["valid"] = len(accepted)
    return accepted, counts, rejected


KEYWORDS = {
    "推荐体验": ["推荐", "不感兴趣", "刷到", "首页"],
    "搜索体验": ["搜索", "搜不到", "搜出来", "搜出来"],
    "播放体验": ["播放", "卡顿", "闪退", "黑屏", "声音", "清晰度", "进度条", "字幕"],
    "互动体验": ["点赞", "评论", "私信", "收藏", "关注", "弹幕"],
    "广告干扰": ["广告", "推广"],
    "账号与隐私": ["隐私", "登录", "账号", "权限", "手机号"],
}


def rule_analyze(record):
    """关键词基线不具有语义理解能力，不能作为AI评测结果。"""
    content = record["content"]
    topics = [key for key, words in KEYWORDS.items() if any(w in content for w in words)]
    if any(w in content for w in ["直播", "购物", "下单", "退款"]):
        topics = ["其他"]
    sentiment = "负面" if any(w in content for w in ["不", "卡顿", "闪退", "黑屏", "烦", "失灵", "太多", "泄露"]) else "正面" if any(w in content for w in ["喜欢", "方便", "好用", "流畅", "准确", "满意"]) else "中性"
    severity = 3 if any(w in content for w in ["无法", "不能播放", "闪退", "黑屏", "泄露"]) else 2 if sentiment == "负面" else 1
    return {"id": record["id"], "topics": topics or ["待确认"], "sentiment": sentiment if topics else "待确认",
            "severity": severity, "evidence": content[:120], "reason": "关键词规则初筛，需要人工核实。"}


def validate_result(item, record):
    if not isinstance(item, dict) or item.get("id") != record["id"]:
        raise ValueError("模型返回的评论编号不匹配。")
    topics = item.get("topics")
    if not isinstance(topics, list) or not topics or any(t not in TOPICS for t in topics):
        raise ValueError("返回了未定义的主题。")
    if item.get("sentiment") not in SENTIMENTS:
        raise ValueError("情绪标签无效。")
    if type(item.get("severity")) is not int or item["severity"] not in (1, 2, 3):
        raise ValueError("影响程度必须是1至3。")
    evidence = item.get("evidence")
    if not isinstance(evidence, str) or not evidence.strip() or len(evidence) > 120 or evidence not in record["content"]:
        raise ValueError("引用不是原文中的连续片段。")
    reason = item.get("reason")
    if not isinstance(reason, str) or not reason.strip() or len(reason) > 200:
        raise ValueError("分类依据为空或过长。")
    return {"topics": list(dict.fromkeys(topics)), "sentiment": item["sentiment"], "severity": item["severity"], "evidence": evidence, "reason": reason}


def validate_batch(payload, records):
    if not isinstance(payload, dict) or not isinstance(payload.get("items"), list):
        raise ValueError("模型没有返回items数组。")
    items = payload["items"]
    # 先核对返回编号，再逐条验证标签和原文引用，全部通过才将整组交给调用方。
    ids = [x.get("id") for x in items if isinstance(x, dict)]
    expected = {r["id"] for r in records}
    if len(ids) != len(records) or set(ids) != expected:
        raise ValueError("模型漏掉、重复或增加了评论编号。")
    lookup = {r["id"]: r for r in records}
    return {i["id"]: validate_result(i, lookup[i["id"]]) for i in items}


def csv_cell(value):
    text = str(value if value is not None else "")
    return "'" + text if text.lstrip().startswith(("=", "+", "-", "@")) or text.startswith(("\t", "\r", "\n")) else text


def make_csv(headers, rows):
    out = io.StringIO(newline="")
    writer = csv.writer(out)
    writer.writerow(headers)
    writer.writerows([[csv_cell(v) for v in row] for row in rows])
    return out.getvalue().encode("utf-8-sig")
