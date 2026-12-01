"""支持普通Python环境和本项目本地依赖。"""
import sys
from pathlib import Path

root = Path(__file__).resolve().parent
packages = root / ".packages"
if packages.exists():
    sys.path.insert(0, str(packages))
check_only = "--check" in sys.argv[1:]
try:
    from app import create_app
    if check_only:
        __import__("openpyxl")
except ModuleNotFoundError as error:
    print(f"启动失败：缺少运行依赖 {error.name}。", file=sys.stderr)
    print("请使用包含 .packages 文件夹的完整压缩包，或使用当前Python执行：", file=sys.stderr)
    print(f'"{sys.executable}" -m pip install --target "{packages}" -r "{root / "requirements.txt"}"', file=sys.stderr)
    raise SystemExit(1)

if __name__ == "__main__":
    if check_only:
        print("运行依赖检查通过。", flush=True)
        raise SystemExit(0)
    print("听见用户：http://127.0.0.1:5050  按Ctrl+C停止。", flush=True)
    create_app().run(host="127.0.0.1", port=5050, debug=False)
