
# AutoQA · Web 版本测试工作台

AutoQA 面向公司内部 QA。每张提测单固定记录版本和环境，包含变更说明、验收条件、已有用例、原型图和 API 文档。QA 可以让 Agent 起草测试计划，编辑并确认后排队运行，最后从报告提取缺陷草稿并在修复版复测。

| 能力 | 首版支持 |
| --- | --- |
| Web 功能 | Chromium 冒烟、功能验收、回归，支持导航、输入、点击、可见性、URL 和文本断言 |
| 原型比对 | PNG/JPEG 原型与指定视口截图对照、像素差异标注、人工判定 |
| API | OpenAPI 3.0/3.1 JSON 的响应契约、HTTP 状态码、JSON Pointer 业务断言和多请求用例 |
| 基础性能 | Locust 单 GET 接口验证，按测试环境启用，1–25 个模拟用户、5–120 秒、P95 与错误率阈值 |
| 证据与复测 | 报告、截图、trace、脱敏接口检查记录、缺陷草稿、同一环境的跨版本复测 |

## 启动

需要 Docker 与 Compose。复制 `.env.example` 为 `.env`，设置 `POSTGRES_PASSWORD`，并把 `AUTOQA_TARGETS` 的地址换成容器可访问的已部署测试站点。一个环境必须配置一个 `resource_group`，共享后端或测试账号、数据的环境应使用相同的组。

```sh
docker compose up -d --build
docker compose exec api python -m autoqa.cli user-add qa
```

首次打开 [AutoQA](http://localhost:8088) 时用创建的账号登录。若 8088 已被占用，可在 `.env` 中设置 `AUTOQA_WEB_PORT`。可重复创建成员账号。首版默认每个账号在同一个团队空间内共享提测、计划和证据。

- Agent 使用 OpenAI 兼容的 `/chat/completions`，设置 `AUTOQA_MODEL_BASE_URL`（包含 `/v1` 时需保留）、`AUTOQA_MODEL_NAME` 和 `AUTOQA_MODEL_API_KEY`。变更说明、验收条件、已有用例、原型名称和 API 操作摘要会发给此端点。未配置模型时可以手工建计划。
- 管理员登录后可在「系统设置」维护测试环境、Agent 模型和测试凭据。页面首次载入部署中的配置。首次保存后，测试环境和模型地址、名称以页面配置为准。
- 在部署端设置 `AUTOQA_CONFIG_KEY` 后，页面可写入并加密保存凭据。用 `uv run python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"` 生成密钥。请和数据库分别保管，并在恢复数据库时使用同一密钥。
- 新实例首个 CLI 账号自动成为管理员。升级时若原库只有一个账号，会为该账号启用管理员权限。也可运行 `docker compose exec api python -m autoqa.cli user-promote qa` 指定实际用户名。
- 测试账号或令牌通过 `AUTOQA_TEST_SECRETS` 按名称配置，并用环境的 `secret_names` 绑定。用例只填凭据名称。Web 用例使用凭据时省略截图和 trace；原型比对请使用无需输入凭据的测试数据与页面。
- 默认用共享卷保存证据。可设置 `AUTOQA_S3_BUCKET`、`AUTOQA_S3_ENDPOINT_URL` 和 Boto3 兼容的 AWS 凭据。证据需要账号访问。
- Compose 默认监听本机。如需多人从其他电脑访问，可通过 HTTPS 反向代理接入，启用 `AUTOQA_SESSION_SECURE=true`。
- 依赖任务以前置用例通过为条件。资源互斥由 PostgreSQL 锁保证。取消会撤回排队任务，并在正在运行的任务结束或超时后记录取消状态。Worker 掉线的运行会标记为执行异常，写操作不会自动重跑。测试数据的准备和清理由团队按测试用例配置。

## 试跑一张提测单

1. 新建提测，填写环境、版本和变更说明。可选上传 OpenAPI JSON 或原型图片。原型条目需填写对应页面路径、业务状态和视口。
2. 生成计划或新建草稿。核对每条用例的依据、预期和依赖关系。编辑器支持逐条编辑用例 JSON，字段定义见 API 的 OpenAPI 文档。
3. 确认计划后，选择用例执行。报告显示用例结果和证据。必要时为待确认的视觉结果填写 QA 判定。
4. 为失败用例生成缺陷草稿。新版本已部署并提测后，点击「选择修复版复测」关联原执行。在修复版需要原型或契约时上传相应附件，沿用同名原型以供复测。

## 本地检查

```sh
uv sync --locked
uv run ruff check autoqa migrations tests
uv run pytest
uv run playwright install chromium
```

将 `AUTOQA_TEST_BROWSER` 设为 `1`，再次运行 pytest 可覆盖真实浏览器执行和视觉证据。接口、浏览器和 Locust 验证使用本地测试服务。模型规划验证使用模拟服务。前端在 `web/` 下运行 `npm ci` 与 `npm run build`。本地开发可将 `AUTOQA_DEV_INLINE=true` 并运行 `uv run alembic upgrade head`、创建账号、启动 `uv run uvicorn autoqa.api:app` 和 `npm run dev`。该模式使用 SQLite 和单执行线程，团队部署使用 Compose 的 PostgreSQL、Redis 和独立 Worker。
