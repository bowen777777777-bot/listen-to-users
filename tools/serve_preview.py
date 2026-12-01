"""在本机运行隔离的浏览器验收实例。"""

import argparse
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root / ".packages"))
sys.path.insert(0, str(root))
import app


def refuse_paid_call(*args, **kwargs):
    raise ValueError("验收预览只运行离线规则。")


def run_preview(port, db_path, model_configured):
    os.environ["DEEPSEEK_API_KEY"] = "local-preview" if model_configured else ""
    app.call_model = refuse_paid_call
    preview = app.create_app(db_path)

    @preview.after_request
    def preview_header(response):
        response.headers["X-Listen-User-Preview"] = "1"
        return response

    preview.run(host="127.0.0.1", port=port, debug=False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=5051)
    parser.add_argument("--db", type=Path, help="指定隔离数据库。省略时使用临时目录。")
    parser.add_argument("--model-configured", action="store_true", help="模拟模型已配置状态。")
    args = parser.parse_args()

    if args.port == 5050:
        parser.error("请给验收实例使用独立于正式程序的端口。")
    if args.db is not None:
        database = args.db.resolve()
        if database == (root / "data" / "feedback.sqlite").resolve():
            parser.error("请给验收实例使用独立的数据库。")
        run_preview(args.port, database, args.model_configured)
    else:
        with TemporaryDirectory(prefix="listen-user-preview-") as workspace:
            run_preview(args.port, Path(workspace) / "preview.sqlite", args.model_configured)
