# 小苏云端技术栈与 Windows 一键部署指南

## 部署结果

**当前在线 Demo** 部署在阿里云 ECS，使用 systemd 常驻运行，SQLite 与日志存放在服务器持久目录 `/var/data`。公开入口为 <http://116.62.247.218:8000/chat>，需要管理员测试账号，认证信息请向项目作者单独索取。当前演示仅使用虚构样例数据，公网 HTTP 尚未启用 TLS。

本指南其余步骤描述的是可选的 **Render 持久磁盘部署方案**，Windows 脚本也会启动 Render 部署向导。它不会管理或更新当前阿里云实例。Render 托管 FastAPI 应用、钉钉 Stream 机器人和 Web 管理后台。SQLite、已上传文档索引、应用设置和运行日志保存在 Render 持久磁盘。应用以单实例运行，避免多个进程并发写入同一个 SQLite 文件。

- 网页工作台：`https://<Render 服务名>.onrender.com/`
- 对话调试：`https://<Render 服务名>.onrender.com/chat`
- 原文引用：`https://<Render 服务名>.onrender.com/source/<段落ID>#p-<段落ID>`
- 健康检查：`https://<Render 服务名>.onrender.com/healthz`

Blueprint 选择 Render 新加坡区域、Starter 常驻 Web 服务和 1 GB 持久磁盘。服务和磁盘都会产生持续费用，具体金额随 Render 价格政策、税费和模型 API 用量变化。创建前以 Render 页面显示的月费和账单为准，不要根据旧截图或预估金额确认。持久磁盘要求付费实例；单实例磁盘绑定，不能水平扩容或跨区迁移。

## 详细技术栈

| 子系统 | 技术和职责 |
| --- | --- |
| 应用运行时 | Python 3.13、uv 和锁定依赖。容器中使用官方 uv 镜像安装依赖，以 `bash scripts/deploy.sh` 单进程启动。 |
| Web 与 API | FastAPI、Uvicorn、Pydantic、Jinja2。提供知识库、聊天调试、对话日志、设置、原文阅读、业务 Mock API 和健康检查。 |
| Agent 与模型 | 支持 OpenAI Chat Completions 兼容接口的函数调用与流式输出。生产默认使用火山方舟 Doubao Seed Lite。模型负责选择知识检索、员工、考勤、订单、时间等工具，代码执行数据查询和统计。 |
| IM 接入 | 官方 `dingtalk-stream` Python SDK 通过 Stream 保持机器人连接。AI 卡片用互动卡片 API 创建与流式更新，卡片失败时回退到 Markdown。 |
| 知识库 | SQLite 保存文档版本、段落和会话。jieba 中文分词与 BM25 检索。pypdf 读取有文本层的 PDF。引用跳转至带段落锚点的只读原文页。 |
| 状态与日志 | SQLite 保存设置、文档索引和对话追踪。独立持久目录存放 WAL 数据库和日志。Render 持久盘挂载到 `/var/data`，数据库位于 `/var/data/data`，日志位于 `/var/data/logs`。 |
| 容器 | Docker 多阶段构建依赖，Python slim 镜像运行。Render Blueprint `render.yaml` 声明服务、区域、端口健康检查、磁盘及环境变量。 |
| 自动化验证 | pytest、HTTPX ASGI transport 和 Mock LLM。验证工具执行、会话隔离、流式输出、引用、迁移往返、密钥排除及持久路径。 |
| Windows 自动化 | PowerShell 7 或 Windows PowerShell 5.1、uv、Node.js LTS/npx、Git。PowerShell 向导运行测试、生成迁移包、开启一次性本地迁移服务与 HTTPS 隧道，并打开 Render Blueprint。 |

## Windows 一键部署

### 事前准备

1. 安装 Git for Windows、uv 和 Node.js LTS。Docker 可用于本地容器验收，但部署向导不要求用户安装 Docker。
2. 从当前公开仓库检出最新 `main` 分支。在仓库根目录运行下列 PowerShell 命令。向导要求本地变更已经提交并推送。
3. 把 `.env.example` 复制为 `.env`，填写 `LLM_API_KEY`、`DINGTALK_CLIENT_ID` 和 `DINGTALK_CLIENT_SECRET`。不要把 `.env` 上传到 GitHub。其余模型地址、模型 ID 和模板 ID 已按当前项目设置提供默认值。
4. 确认本机已有 `data/xiaosu.sqlite` 和要迁移的 `logs/`。向导会把 SQLite 快照和运行日志打包。数据库中的本机原文链接会剔除，部署时由新 HTTPS 地址替代。

### 启动部署向导

```powershell
Set-ExecutionPolicy -Scope Process Bypass
.\scripts\deploy-windows.ps1
```

`-SkipTests` 可在已经单独跑过完整测试时跳过自动测试。默认情况下不应跳过。

向导会自动：

1. 检查 uv、npx、`.env`、本地数据库、Git 分支及远程提交状态。
2. 执行 22 项自动测试。
3. 生成仅含 SQLite、日志和统计清单的迁移 ZIP。包不含 `.env` 或任何 API Secret。
4. 生成一次性迁移令牌和独立的云端管理员口令，在本机回环地址启动受令牌保护的临时文件服务，再通过 HTTPS 临时隧道提供给云端。
5. 打开 Render Blueprint 页面。你需要登录 Render、核对最终价格、确认磁盘和服务创建，并将本机 `.env` 中三个密钥填进 Render 的安全环境变量表单。
6. 把脚本生成的一次性迁移 URL 和令牌、云端管理员口令填入相应环境变量字段。Render Blueprint 中的服务环境变量已经列出这些名字。
7. 等待首次镜像构建、健康检查和数据导入。输入 Render 服务 HTTPS 地址，脚本会检查健康检查和管理员聊天页登录。
8. 完成后关闭临时通道并删除迁移 ZIP。随后在 Render 环境变量中删除 `CLOUD_MIGRATION_URL` 和 `CLOUD_MIGRATION_TOKEN`。

云平台的账户登录、费用确认和创建动作需要由账户持有人在 Render 页面完成。脚本不会读取浏览器中的 Render 登录资料，也不会替你确认付费订单。

### 首次上线验收

- 匿名打开 `/chat` 应返回 401。使用用户名 `admin` 和向导生成的云端口令可登录。
- 在对话调试页问“员工每年有几天年假？”，核对答案、引用链接和对应日志。
- 点击引用，确认地址使用 Render HTTPS 域名，且原文高亮正确。
- 在钉钉私聊小苏，核对 Stream 已连接、机器人回复可用。
- 在后台上传一份测试文档，确认检索命中；删除后确认不再命中。
- 在 Render 控制台确认服务和 1 GB Disk 均显示正常。重启服务后再次检查原文档与对话记录，确保数据来自持久盘。
- 删除临时迁移 URL 和令牌后，查看服务仍能正常重启。

### 钉钉切换注意事项

同一组钉钉应用凭据不要长期在本机和云端运行两个 Stream Worker。云端验收通过后停止本机小苏服务，再在钉钉复测。否则两边可能同时收到同一消息并重复回复。云端服务的原文链接域名由 `RENDER_EXTERNAL_URL` 自动确定。

## 迁移工具与安全行为

- 导出：`uv run python -m scripts.export_cloud_data [输出ZIP路径]`
- 导入：`uv run python -m scripts.import_cloud_data <迁移ZIP路径>`
- HTTPS 下载：`scripts/deploy.sh` 首次启动时调用 `scripts.fetch_cloud_data`，限 100 MiB，检查归档路径后解包。
- 导入校验：SQLite `PRAGMA integrity_check` 必须为 `ok`。成功后在持久卷写入 `.cloud-migration-imported`，之后重启不会覆盖云端新数据。
- URL 与密钥保护：迁移包会移除本机 `public_base_url` 和 SQLite 设置中的 `llm_api_key`，避免云端回答产生指向本机的引用或将密钥复制到云盘。运行模型 Key 从 Render 环境变量注入。
- 访问控制：后台由 `ADMIN_PASSWORD` Basic Auth 保护。向导为 Render 生成单独口令。公网读取原文引用仍属于持有链接即可访问的演示机制。
- 备份：Render 持久盘不是独立备份。部署后应定期执行 SQLite 一致性备份并将归档保存到受控位置。迁移 ZIP 含对话记录和日志，须按敏感数据管理。

## 成本、运行限制与回滚

- Render 服务和持久磁盘会持续计费，模型 API 用量另计。准确金额以创建页面和 Render 账单为准。
- 临时 HTTPS 隧道仅服务于第一次迁移。稳定服务只依赖 Render 托管，不依赖开发电脑继续运行。
- Render 单实例持久盘不能用作多实例共享数据库。升级架构前应先把 SQLite 迁移到托管 PostgreSQL 和对象存储。
- 云端切换失败时，先停止 Render 服务或断开钉钉凭据，恢复本机服务。保留原本机 `data/xiaosu.sqlite` 不变，迁移包仅为快照。
- Render 网站服务可以看到后台页面和日志，持久盘中的数据库仍可能含员工提问与工具追踪。当前均为演示资料，不要迁移正式个人信息或敏感公司文件。

## 完成状态与可复现验证

本项目已验证 Docker 镜像构建、本机 Docker 持久卷写入和容器健康检查。22 项 pytest 通过。阿里云 ECS 上的 systemd 服务、持久目录、公网健康检查和网页年假问答已经实测。**Render 服务创建和 Render 专属迁移仍需在账户持有人确认费用并登录 Render 后完成**。
