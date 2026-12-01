# API与实现说明

## 接口

仅本机使用，GET返回状态或文件。POST/PATCH必须带 `X-App-Request: listen-user`，JSON请求使用Content-Type application/json。页面使用fetch自动添加。

| 方法和地址 | 输入 | 输出 |
|---|---|---|
| GET /api/config | 无 | 可用主题、模型是否配置、预算和用量，不返回密钥 |
| POST /api/import | multipart file、provenance | 批次id、导入对账 |
| POST /api/demo | 无 | 新模拟批次 |
| GET /api/template | 无 | 空白采集CSV |
| GET /api/batches | 无 | 批次列表 |
| GET /api/batches/{id} | 无 | 批次、评论、问题、状态、调用记录 |
| POST /api/batches/{id}/analyze | {mode:rule或llm} | 202，启动后台任务；重复启动409 |
| PATCH /api/comments/{id} | topics、sentiment、severity、evidence、reason、reviewer_note | 保存人工核实，保留original |
| PATCH /api/batches/{id}/priority | topic、priority、note、effort | 保存人工优先级和成本估计 |
| GET /api/batches/{id}/export/{kind} | kind为csv/html/json | 文件下载，JSON包含审计 |

非法输入返回400，运行中冲突409，大文件413，本机访问/请求来源不合适403；其他失败返回通用500，不向浏览器暴露栈信息和密钥。读取不存在的批次当前返回400。

## 数据与状态

SQLite持久化batches、comments、priorities、calls、audit五张表。评论id为批次id加序号，原平台id另存source_id。topics存JSON数组，original保留自动分析结果，人工修改只更新当前结果。批次导入计数与未导入行号保存在batches。

状态：pending → analyzing → analyzed → reviewed；analyzing失败进入failed，再次启动仅选pending/failed。正在分析时禁止人工修改和排序。全局线程锁限制一个分析任务，SQLite事务确保每批持久化和预算预留。规则与模型结果不在同一已完成批次内自动切换。

一组5条评论，模型结果必须覆盖相同编号，不允许漏号、重号、非法主题、空引用或引用不属于原文。任一条违反条件，本组标failed，停止后续调用；不假装规则结果是AI结果。恢复后重试该组。

## 控制与限制

- 当前为单用户本地原型，不含账户、云部署和跨设备同步。
- 服务绑定127.0.0.1，校验Host与自定义请求头，默认无CORS；页面和报告转义原文，CSV防公式执行。
- 密钥从环境变量或.env读取，数据库和导出不保存密钥。真实AI只收到评论id与正文，不上传来源与评分；采集者仍应先去除正文中的个人信息。
- 按实际用量显示估算费用；每请求保守预留1元，达到0—50元配置上限则不发请求。调用失败保留预留，不自动重试收费请求。
- 整体不依赖RAG，也没有动态工具选择循环。采用固定工作流，由人作最终判断。
- 单条影响severity 1—3，P0/P1/P2分数阈值是待验证的启发式，不能作为真实业务优先级模型。
- 项目启动会恢复中断状态，因此不要多个进程同时访问同一数据库；实际发布前应改为生产任务队列、认证、权限和完整日志。

## 课程代码借鉴

第三周project02的数据清洗、模型调用、图表和报告分层给本项目提供结构参考；原新闻字段不适用于评论。本项目独立实现导入校验、评论JSON校验、人工复核与预算控制。原课程代码未改动。
