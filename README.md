# Agents

企业级多功能 Agent 助手：基于大模型的智能客服与知识助手，支持文档解析与可视化、多轮对话、知识库检索与工具调用。

- **演示站点**：[https://agent.extremist.top](https://agent.extremist.top)
- **代码仓库**：[https://github.com/21123213/agent](https://github.com/21123213/agent)

> 本地开发：复制 `.env.example` → `.env` 后填密钥；后端见 [server/README.md](./server/README.md)，前端见 [web/README.md](./web/README.md)。生产闲置机零源码部署见 [deploy/docker-compose.yml](./deploy/docker-compose.yml)。

## 功能概览

| 模块 | 说明 |
|------|------|
| **RAG 知识库** | 上传 → Unstructured 解析 → 切片 → Embedding → MySQL 元数据 + Milvus 向量；Celery 异步入库 |
| **检索问答** | 问句改写 → 向量 + BM25 混合检索 → RRF 融合 → 可选 Cross-Encoder / DashScope 重排；快速 / 深度检索可切换 |
| **Reasoner Agent** | LangGraph：`load_context` → ReAct / Plan-Execute → 工具执行 / 人机补参 → 收口；Redis Checkpoint |
| **Skill 扩展** | `SKILL.md` + 工具白名单 + 注册表；前端显式勾选 skill，多 skill 可并存 |
| **Workspace** | 会话级附件桌面（与知识库隔离）：上传解析 → 范围读/压缩 → 结构化写出；配额与 TTL GC |
| **AskData** | 智能问数：NL2SQL、权限与 SQL 护栏、指标口径 |
| **旅游 Skill** | 天气 / 检索 / 路线 / 住宿 / 接驳等工具（密钥走环境变量） |
| **可观测** | OpenTelemetry → Jaeger；可选 LangSmith；Reasoner transcript / trace 落盘 |
| **前端** | 登录注册、知识库与文件进度、RAG 聊天、Agent、AskData、技能选择器 |

## 项目结构

```
agent/
├── server/                             # FastAPI 后端（PYTHONPATH=server）
│   ├── app/
│   │   ├── main.py                     # 应用入口
│   │   ├── settings.py                 # 配置（对应 .env）
│   │   ├── celery_app.py               # Celery：入库 / 抽取 / 记忆等
│   │   ├── api/                        # HTTP 路由与 schemas
│   │   │   ├── auth_router.py          # 登录注册 / JWT
│   │   │   ├── kb_router.py            # 知识库
│   │   │   ├── files_router.py         # 知识库文件上传与处理状态
│   │   │   ├── rag_router.py           # RAG 会话与流式问答
│   │   │   ├── reasoner_router.py      # Agent / Reasoner SSE
│   │   │   ├── workspace_router.py     # 会话 Workspace 附件
│   │   │   ├── askdata_router.py       # 智能问数
│   │   │   └── admin_router.py         # 管理端
│   │   ├── agents/
│   │   │   ├── rag/                    # RAG Agent 与检索流水线
│   │   │   │   ├── pipeline/           # parse / chunk / enhance / retrieve_* / fusion / reranker
│   │   │   │   ├── memory/             # 短记忆窗口 + 长期记忆抽取
│   │   │   │   ├── cache/              # unit 级 QA 缓存
│   │   │   │   └── tasks.py            # Celery 入库任务
│   │   │   ├── reasoner/               # LangGraph Reasoner 运行时
│   │   │   │   ├── graph.py / nodes.py # 图拓扑与节点
│   │   │   │   ├── tool_exec.py        # 并行 / depends_on 分层执行
│   │   │   │   ├── skills/             # skill 注册表（显式 skill_ids）
│   │   │   │   ├── tools/              # core / travel / rag_search / workspace / askdata
│   │   │   │   └── travel/             # 博查 / 和风 / 高德 / 道旅等客户端与服务
│   │   │   ├── workspace/              # 会话文件区（磁盘卷，非 MinIO）
│   │   │   ├── askdata/                # NL2SQL / 护栏 / 指标
│   │   │   └── assistant/              # 预留
│   │   ├── common/                     # LLM 路由、重试熔断、OTel / transcript
│   │   └── infra/                      # MySQL、Redis、Milvus、仓储
│   ├── prompts/reasoner/               # base_system + skills/*/SKILL.md
│   ├── scripts/                        # 库表检查等
│   ├── tests/
│   └── README.md
├── web/                                # React + Vite + Ant Design
│   ├── src/
│   │   ├── api/                        # auth / files / rag / reasoner / workspace / askdata
│   │   ├── pages/Main/                 # TabQa / TabAgent / TabAskData / 管理
│   │   ├── components/                 # SkillPicker、ChatMarkdown 等
│   │   └── utils/
│   ├── nginx.conf                      # 同域 /api 反代（含上传体积限制）
│   └── Dockerfile
├── deploy/
│   └── docker-compose.yml              # 闲置机：仅 image:，从 GHCR / tar 加载
├── test_code/                          # 离线评测、对比、失败复查
│   ├── eval_rag.py / eval_compare.py
│   ├── review_failures.py
│   └── EVAL_README.md
├── docker-compose.yml                  # 开发机：含 build:
├── Dockerfile                          # server + worker 共用镜像
├── pyproject.toml / uv.lock            # Python 依赖（提交锁文件）
├── requirements.txt
├── .env.example                        # 环境变量模板（勿提交真实 .env）
└── README.md
```

以下目录由运行产生或含密钥，**已在 `.gitignore` 中忽略**，不会进仓库：

| 忽略项 | 说明 |
|--------|------|
| `.env` | 密钥与本地配置；只提交 `.env.example` |
| `logs/`、`data/`、`uploads/`、`db/` | 运行日志、Workspace 落盘、本地库文件 |
| `docs/`、`sql/`、`cases/` | 本地方案/脚本类材料（按需自行保留） |
| `web/node_modules/`、`web/dist/`、`.venv/` | 依赖与构建产物 |

## 技术栈（摘要）

- **后端**：FastAPI、Celery、MySQL/TDSQL、Redis、Milvus（本地 lite / 部署 standalone）、Unstructured、DashScope Embedding/Chat
- **Agent**：LangGraph Reasoner；Skill = 说明书 + 工具白名单；多模型主备、重试与熔断
- **前端**：React、Vite、TypeScript、Ant Design；生产同域相对路径 `/api`
- **部署**：Docker Compose；业务镜像 `agents-server` / `agents-web`；可选 Cloudflare Tunnel 外网访问
- **观测**：OpenTelemetry → Jaeger；可选 LangSmith；Reasoner 双文件产物（transcript / trace）

## 本地快速启动

```cmd
:: 1) 依赖
cd /d d:\agent
uv sync
copy .env.example .env
:: 编辑 .env：TDSQL_*、DASHSCOPE_*、Redis 等

:: 2) API
.venv\Scripts\activate.bat
uvicorn app.main:app --reload --app-dir server --host 0.0.0.0 --port 8000

:: 3) Worker（另开终端；Windows 用 solo）
set PYTHONPATH=server
celery -A app.celery_app.celery_app worker --loglevel=info --pool=solo

:: 4) 前端
cd web
npm install
npm run dev
```

- API 文档：http://127.0.0.1:8000/docs  
- 健康检查：`GET /health`  
- 前端开发默认：http://127.0.0.1:5173  

Docker 开发构建：`docker compose build && docker compose up -d`。  
服务机更新：构建并 `docker save` 业务镜像 → 对端 `docker load` + `deploy/docker-compose.yml` 滚动升级。

## 架构要点（与简历对应）

### RAG

解析 → 清洗/切片 → 向量化 → 索引；MySQL 存元数据与切片，Milvus 存向量；Celery 异步。检索侧：改写、向量 + BM25、可调权 RRF、重排；快速（偏向量）/ 深度（全链路）可切换。知识库文件入 DB；会话 Workspace 附件走独立磁盘链路。

### Agent

LangGraph 编排：上下文加载 → ReAct / Plan-Execute → 工具执行（可并行与依赖分层）→ 人机补参 → 收口。会话状态 Redis/DB 可断点续跑。控制面（Harness）与检索 / SQL / 文件等能力解耦。短记忆摘要 + 滑窗与 Token 预算；长期偏好异步抽取后语义召回注入。

### Skill

新增领域以更新 `SKILL.md` + 注册 `skill_id` / 工具为主，图拓扑尽量不变。Workspace Skill：受控目录、配额、staging 写出与 GC，与知识库隔离。

## License

MIT
