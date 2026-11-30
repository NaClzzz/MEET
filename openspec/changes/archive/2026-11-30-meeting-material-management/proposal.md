# Proposal

## Why

阶段 0 已完成基础架构与轻量认证骨架搭建，当前会议工作台仍为占位空壳。进入阶段 1（MVP 核心闭环）第一步需要先落地「会议与资料管理」，为后续 1.2 音视频异步转写、Markdown 解析切片及 Agent 纪要生成提供稳定的数据模型、文件存储抽象与工作台入口。

## What Changes

- **会议全生命周期管理（按用户隔离）**：支持已登录用户创建、列表检索、编辑、删除本人名下的会议，后端通过 `created_by` 严格隔离不同账号的数据；前端在切换演示账号或退出登录时清空服务端状态缓存并重置选中会议。
- **会议资料管理与存储抽象**：新增 `StorageProvider` 存储抽象与 `LocalStorageProvider` 本地磁盘实现，支持向本人会议上传音频、视频与 Markdown 资料，提供列表查看、文件下载、删除以及基于短效访问票据的受保护在线预览（原生音视频 `HTTP Range` 播放 + `react-markdown` 文档渲染）。
- **会议工作台前两阶段界面落地**：完善前端「会议工作台」左侧会议列表（搜索、新建弹窗、快速切换）与右侧前两个 Tab（`信息编辑`、`资料管理`），基于现有 shadcn/ui（Base UI `base-nova`）扩展所需基础组件。

## Capabilities

### New Capabilities

- `meeting-management`: 按用户隔离的会议创建、搜索列表、详情编辑、级联删除与前端账号切换缓存隔离能力。
- `material-management`: 基于可插拔存储抽象的会议资料上传校验、列表查询、短效票据鉴权在线预览（音视频与 Markdown）、下载与删除能力。

### Modified Capabilities

- 无（阶段 0 尚未沉淀 spec）。

## 不做范围（Out of Scope）

- 音视频转写任务调度、`ffmpeg` 抽音轨、千问 ASR 调用、逐字稿展示与说话人校对（Tab 3 保持占位，留至 1.2 实现）。
- Markdown 文本解析、双层切分、Embedding 向量化入库与检索。
- 会议纪要生成、Critic 自检、HITL 局部修订与归档（Tab 4 保持占位）。
- 全局 AI 助手流式问答与运行观测看板功能。
- 对象存储（MinIO / S3）具体实现（本次仅完成 `StorageProvider` 接口抽象与本地磁盘实现）。
- 跨用户共享会议、成员邀请或复杂的组织/RBAC 权限控制。

## Impact

- **后端**：新增 `meetings`、`materials` ORM 模型与 Alembic 迁移脚本；新增 `StorageProvider` 抽象与本地存储实现；在 `security.py` 增加资源短效访问票据签发/校验并加固 `get_current_user`；新增 `meetings` 与 `materials` REST 路由并引入 `python-multipart` 依赖；补充 `pytest` 集成测试。
- **前端**：引入 `react-markdown`（及 `remark-gfm`）；按 Base UI `base-nova` 规范补充 shadcn/ui 组件；改造 `MeetingsPage`（左侧列表 + `信息编辑` + `资料管理`）及 `AccountSwitcher`/认证缓存清理逻辑。
- **基础设施与配置**：更新 `.env.example` 与 `.gitignore`（增加本地存储目录与上传大小/票据过期配置）。
