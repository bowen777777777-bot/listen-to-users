# 听见用户

这是一个处理产品评价的本地原型。它将 CSV 或 Excel 中的评价整理为可回查原文、可人工核实和调整优先级的问题清单，并导出 HTML 简报、CSV 明细和 JSON 记录。

## 安装与启动

需要 Python 3.10 或更高版本。将 ZIP 完整解压，在解压目录打开终端，依次执行相应命令。安装依赖时需要能访问本机配置的 Python 软件包源。

```powershell
# Windows PowerShell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\启动.cmd -CheckOnly
.\.venv\Scripts\python.exe run.py
```

Windows 上若 Python 命令为 `python`，把第一行的 `py -3` 换成 `python`。安装后也可以双击 `启动.cmd` 打开本地服务。

```sh
# macOS 或 Linux
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python run.py
```

在浏览器打开 <http://127.0.0.1:5050/>。按 Ctrl+C 停止服务。默认数据库在首次启动时创建于 `data/feedback.sqlite`。一个项目目录运行一个服务实例。

## 体验一次分析流程

1. 点击「体验模拟数据」，或在导入区上传自己的 CSV／Excel 文件并点击「导入并检查」。随包样本为模拟评价，共 39 条输入，其中 36 条有效。
2. 保留「关键词初筛 · 无需模型」，点击「开始分析」。问题看板将负面反馈按主题归类。
3. 在问题卡片点「查看负面原文」，再点「查看与核实」。可以改主题、情绪和影响程度，填上核实说明后保存。
4. 回到问题看板，确认优先级并填写依据。导出 HTML 简报、CSV 明细或 JSON 记录。

自有评价可从 `sample_data/真实评论采集模板.csv` 开始整理。评论内容为必填列，建议保留原编号、来源和日期。CSV 支持 UTF-8 和 GB18030，Excel 支持 .xlsx 格式。单次最多 1000 条、10 MB，单条正文最多 2000 字。同批次相同正文会去重。上传前应清理与分析无关的身份信息。

## 配置 DeepSeek 语义分析

如需调用模型，把 `.env.example` 复制为 `.env` 并填写自己的 `DEEPSEEK_API_KEY`。重启程序后建立新批次，在「开始分析」旁选择「DeepSeek 语义分析 · 已配置」。关键词模式无需密钥。模型按每组最多 5 条调用，任一批次校验失败后暂停后续请求，已完成结果保留。「继续／重试」只处理失败和待处理评论。

默认模型为 `deepseek-flash`。每请求预留 1 元，本地累计上限默认为 50 元。预留和估算金额供本地控制，实际费用以服务商账单为准。密钥与初始化后的数据库保存在各自的运行环境。

## 测试与开发

- 使用当前环境的 Python 运行 `python -m unittest discover -s tests -v`。用例使用临时数据库和模拟模型。
- 如需浏览器验收，用当前 Python 运行 `python tools/serve_preview.py`，再另开终端执行 `node tools/browser_test.cjs`。该测试使用 Edge 与 Playwright。可以用 `LISTEN_USER_NODE_MODULES` 指定含 Playwright 的依赖目录。预览服务默认使用 5051 端口。
- `tools/evaluate.py --help` 提供独立标签评测参数。用 `python tools/evaluate.py --export <导出的记录JSON> --gold <标注CSV>` 比对首次结果和人工标签。随包的 `sample_data/人工标注模板.csv` 是待填写的空表。
- `app.py` 提供本地 API 和任务控制。`engine.py` 负责文件读取、规则初筛与结果校验。`storage.py` 维护 SQLite。`prompts.py` 保存系统提示词和任务模板。`templates/` 和 `static/` 分别保存页面模板与前端资源。
- 详细设计见 [架构与流程](docs/架构与流程.md) 和 [API与实现说明](docs/API与实现说明.md)。
