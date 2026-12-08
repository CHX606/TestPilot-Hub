# TestPilot Hub

从 PRD 和 OpenAPI 文档检索证据，用 LangGraph 生成回归测试。校验器检查用例引用和接口路径，通过后存入 SQLite 等待人工审核。

## 源码入口

| 模块 | 实现 |
| --- | --- |
| 用例生成 | [LangGraph 工作流](back/workflows/generation_graph.py)，串联检索、模型生成、证据校验和待审入库 |
| 检索 | [检索服务](back/knowledge/retrieval/rd_retriever.py)，使用 OpenSearch 混合检索、领域词改写、章节去重和 CrossEncoder 精排 |
| 证据校验 | [校验器](back/knowledge/retrieval/grounding.py)，检查用例引用的切片和 OpenAPI 方法、路径 |
| 套件审批 | [持久化模块](back/infrastructure/persistence/hub_store.py)，以版本号防止重复审批并保存历史版本 |
| 日常回归 | [脚本执行器](back/execution/regression_runner.py)和 [Redis 账号池](back/execution/account_pool.py)，用于在隔离测试环境运行已审核的脚本 |
| UI 改版 | [定位器示例](back/workflows/locator_healing.py)，根据无障碍名称变化提出定位器修改 |

## 本地运行

在仓库根目录使用 Python 3.12。以下为 Windows PowerShell 命令。

~~~powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m pytest -q
~~~

运行在线生成服务还需启动 OpenSearch 和 Redis，准备模型配置。

~~~powershell
Copy-Item .env.example .env
docker compose up -d
.\.venv\Scripts\python.exe -m uvicorn back.api:create_app --factory --host 127.0.0.1 --port 18000
~~~

在 .env 中填写模型服务的 API_KEY、BASE_URL 和 MODEL。首次执行检索需下载 BAAI/bge-small-zh-v1.5 和 BAAI/bge-reranker-v2-m3。使用本地 ONNX 权重时，再配置 RERANKER_BACKEND、RERANKER_MODEL_PATH 和 RERANKER_ONNX_FILE。

访问 <http://127.0.0.1:18000/docs>。先调用 POST /api/knowledge/ingest 导入示例文档，再调用 POST /api/suites/generate 提交需求。结果包含证据校验结论和待审套件，审批时须传入当前版本号。

此公开版提供生成与审核的本地 API、检索和回归核心源码。完整开发环境中的前端工作台、故障注入靶机和复现实验未打包。接入回归执行器时由调用方提供隔离测试服务与测试账号。
