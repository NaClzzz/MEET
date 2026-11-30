# Design

## Context

- **现有基线**：后端已基于 `FastAPI + SQLAlchemy 2.0 (async) + Alembic + PostgreSQL 17` 搭建好轻量 JWT 登录（`users` 表、`get_current_user`、林川/陈默双演示账号）；前端已基于 `Vite+ + React 19 + TypeScript 7 + TanStack Query + ky 2.2 + Tailwind CSS v4 + shadcn/ui (Base UI base-nova)` 搭建好三视图壳子，其中 [MeetingsPage.tsx](file:///d:/Codes/Projects/Portfolio-Project/MEET/frontend/src/features/meetings/MeetingsPage.tsx) 为空占位页面。
- **核心约束**：本次聚焦阶段 1.1「会议与资料管理」（见 `proposal.md`），采用**按用户数据隔离**策略，且需为后续 1.2 转写/解析与 2.x 纪要生成预留干净的模型、存储抽象与路由边界。

## Goals / Non-Goals

**Goals:**
- 建立 `meetings` 与 `materials` 关系表结构及 Alembic 迁移，确保用户级数据隔离。
- 提供可插拔的 `StorageProvider` 存储抽象与流式分块落盘的 `LocalStorageProvider`。
- 设计支持 `HTTP Range` 的受保护资源访问方案，避免将大体积音视频全量读入前端内存。
- 落地极简风格的会议工作台前两个 Tab（`信息编辑`、`资料管理`），并在切换账号/退出时彻底隔离前端缓存。

**Non-Goals:**
- 不实现 Redis/ARQ 异步队列、转写状态机、Markdown 切分入库或任何 LLM 调用。
- 不实现 MinIO/S3 具体客户端（仅保留 `StorageProvider` 抽象接口）。
- 不做跨用户协作分享或细粒度 RBAC 权限表。

## Decisions

### 1. 数据模型与级联删除设计（Alembic `0002_add_meetings_and_materials.py`）

- **`meetings` 表**：
  - `id` (`Integer`, PK, autoincrement)
  - `created_by` (`Integer`, FK `users.id`, `ON DELETE CASCADE`, indexed, NOT NULL)
  - `title` (`String(200)`, NOT NULL)
  - `start_time` (`DateTime(timezone=True)`, nullable)
  - `end_time` (`DateTime(timezone=True)`, nullable)
  - `host` (`String(100)`, NOT NULL, default `""`)
  - `participants` (`Text`, NOT NULL, default `""`) — 轻量文本存储参会人（如 `"林川、陈默"`），与原型一致，避免引入额外多对多关联表。
  - `agenda` (`Text`, NOT NULL, default `""`)
  - `created_at` / `updated_at` (`DateTime(timezone=True)`, `server_default=func.now()`, 更新时刷新 `updated_at`)
- **`materials` 表**：
  - `id` (`Integer`, PK, autoincrement)
  - `meeting_id` (`Integer`, FK `meetings.id`, `ON DELETE CASCADE`, indexed, NOT NULL)
  - `uploaded_by` (`Integer`, FK `users.id`, NOT NULL)
  - `original_filename` (`String(255)`, NOT NULL)
  - `material_type` (`String(16)`, NOT NULL) — 枚举值 `'audio' | 'video' | 'markdown'`
  - `mime_type` (`String(128)`, NOT NULL)
  - `file_size` (`BigInteger`, NOT NULL)
  - `storage_key` (`String(512)`, unique, NOT NULL) — 格式 `meetings/{meeting_id}/{uuid4().hex}{ext}`
  - `created_at` (`DateTime(timezone=True)`, `server_default=func.now()`)
- **删除顺序**：删除会议或单条资料时，先收集待清理 `storage_key` 列表并提交数据库删除事务；事务成功后再逐一调用 `StorageProvider.delete(storage_key)` 做尽力清理（失败仅记日志，避免回滚破坏事务一致性或因先删文件后回滚产生幽灵记录）。

### 2. 文件存储抽象与流式上传校验（`backend/app/providers/storage.py`）

- **抽象层**：定义 `StorageProvider`（`Protocol` / `ABC`），暴露 `save_upload(meeting_id, upload_file, ext, max_bytes) -> StoredObject(storage_key, file_size)`、`resolve_local_path(storage_key) -> Path` 与 `delete(storage_key) -> None`。
- **本地实现（`LocalStorageProvider`）**：
  - 配置项：`storage_local_dir`（默认相对后端根目录的 `storage`，即 `backend/storage`，并加入 `.gitignore`）、`max_media_upload_bytes`（默认 `200 * 1024 * 1024`）、`max_markdown_upload_bytes`（默认 `10 * 1024 * 1024`）、`material_token_expire_minutes`（默认 `10`），同步补充至 `.env.example`。
  - **路径安全**：基于 `Path.resolve()` 校验解析后的路径严格位于 `base_dir` 之内，杜绝 `..` 路径穿越。
  - **流式分块落盘**：以固定分块（如 1MB）读取 `UploadFile` 写入临时路径；若累计字节超过对应上限，立即关闭并删除临时文件，返回 `413 Payload Too Large`；全部成功后再原子重命名至最终 `storage_key` 路径。若随后写库失败，同样清理已落盘文件。
- **扩展名白名单**：
  - 音频：`.mp3`、`.wav`、`.m4a`、`.ogg`、`.flac`（`<= 200MB`）
  - 视频：`.mp4`、`.mov`、`.mkv`、`.webm`（`<= 200MB`）
  - Markdown：`.md`、`.markdown`（`<= 10MB`）

### 3. 短效资源访问票据（Scoped Material Access Token）

- **动机**：浏览器原生 `<audio src="...">` / `<video src="...">` 与直接文件下载无法携带 `Authorization: Bearer <JWT>`；若前端先用 `ky` 拉取 Blob 再播放，几十 MB 音视频会消耗内存且丢失 `HTTP Range` 拖动能力。
- **方案**：
  - 在 `backend/app/core/security.py` 新增 `create_material_access_token(user_id: int, material_id: int)`：签发包含 `typ="material_access"`、`uid=user_id`、`mid=material_id`、`iat`、`exp`（10 分钟）的 JWT，故意**不设置**用户登录 `sub`。
  - 加固 `get_current_user`：显式检查 `payload.get("typ") == "material_access"` 时直接抛出 `401`，确保资源票据无法越权调用任何常规业务接口。
  - 新增 `verify_material_access_token(token: str, expected_material_id: int) -> int`：校验签名、未过期、`typ == "material_access"` 及 `mid == expected_material_id`，返回 `uid`。
  - `GET /api/v1/materials/{material_id}/content` 校验票据后，再查库确认资料存在且所属会议 `created_by == uid`，使用 FastAPI `FileResponse` 返回文件（原生支持 `HTTP Range`）。当 `download=true` 时设置 `Content-Disposition: attachment; filename*=UTF-8''...` 还原原始文件名。
- **备选方案与取舍**：曾考虑签名 URL（HMAC）或 `ky` Blob 拉取；复用 PyJWT 签发 scoped token 无需维护第二套签名格式，且天然支持 `HTTP Range` 与 10 分钟自动过期。

### 4. REST API 契约（均挂载于 `/api/v1`）

除 `GET /materials/{material_id}/content` 使用 `?token=<jwt>` 鉴权外，其余接口均依赖 `get_current_user` 鉴权；跨用户访问他人会议或资料统一返回 `404`。

- `GET /meetings?q=<keyword>`：返回当前用户的会议列表（含 `material_count` 计数），按 `updated_at DESC, id DESC` 排序。
- `POST /meetings`：创建会议（`201`），`title` 去首尾空白后非空，起止时间均存在时校验 `end_time >= start_time`。
- `GET /meetings/{meeting_id}`：获取本人会议详情。
- `PATCH /meetings/{meeting_id}`：局部更新本人会议字段并校验主题与时间先后。
- `DELETE /meetings/{meeting_id}`：删除本人会议（`204`），级联删资料并清理磁盘文件。
- `GET /meetings/{meeting_id}/materials`：获取本人会议下资料列表（包含 `uploader_name`）。
- `POST /meetings/{meeting_id}/materials`：`multipart/form-data` 上传单份资料（`201`）。
- `DELETE /meetings/{meeting_id}/materials/{material_id}`：删除本人会议下指定资料（`204`）并清理磁盘文件。
- `POST /materials/{material_id}/access-token`：为本人会议资料签发短效票据，返回 `{ token, expires_in, content_url }`。
- `GET /materials/{material_id}/content?token=<jwt>&download=<bool>`：返回资料文件内容（支持 `Range` 与附件下载）。

### 5. 前端架构与交互设计

- **缓存与选中态隔离**：
  - 在 `useLoginMutation`、`useDemoSwitchMutation` 成功回调及 `AccountSwitcher` 退出登录时调用 `queryClient.clear()`。
  - 在 `MeetingsPage` 中记录当前选中的 `selectedMeetingId`，监听 `user?.id` 变化或当前会议从列表消失时自动重置，避免跨账号残留。
- **工作台布局（对标 `prototype.html` 与极简原则）**：
  - 左侧边栏：搜索框（`Input`）+ 新建按钮（`Button` + `Dialog` 弹窗表单，支持只填主题快速创建）+ 会议列表（展示主题、时间/资料数，选中高亮）。
  - 右侧详情区：头部展示会议标题、起止时间/主持人/参会人摘要与删除按钮（二次确认 `Dialog`）；下方四个 Tab：
    - `信息编辑`：`react-hook-form + zod` 表单编辑主题、起止时间、主持人、参会人、议程并保存。
    - `资料管理`：上传按钮（支持选择音频/视频/Markdown 文件）、资料表格（文件名、类型徽章、格式化体积、上传人、上传时间、操作：`查看` / `下载` / `删除`）。
    - `转写任务`、`会议纪要`：保留阶段 1.2/1.3 占位提示，不提供无效假动作。
- **在线查看弹窗**：
  - 点击「查看」先请求 `POST /materials/{id}/access-token`。
  - 音视频：在 `Dialog` 中直接渲染 `<audio controls src={contentUrl} />` 或 `<video controls src={contentUrl} />`。
  - Markdown：通过 `fetch(contentUrl)` 获取文本后，在 `Dialog` 中使用 `react-markdown` + `remark-gfm` 渲染。
- **shadcn/ui（Base UI `base-nova`）扩展**：
  - 通过 `pnpm dlx shadcn@latest add dialog textarea label` 补充组件；遵循既有经验，检查并替换可能生成的 `import { cn } from "cn"` 为 `@/lib/utils`，确保不引入 `radix-ui` 或 `cn` 包。

## Risks / Trade-offs

- **[Risk] 数据库删除提交后清理磁盘文件失败导致孤儿文件** → **Mitigation**：采用“先删 DB 再 best-effort 删磁盘”策略保障事务一致性，删除异常记录结构化告警日志，后续可按需加定时巡检清理脚本。
- **[Risk] 短效预览 URL 查询参数 `?token=` 可能出现在代理/服务端访问日志中** → **Mitigation**：票据有效期收敛至 10 分钟、严格绑定 `uid + mid + typ="material_access"`，且主鉴权 `get_current_user` 拒绝此类票据，将泄露影响面限制在单份资料只读范围内。
- **[Risk] `LocalStorageProvider` 仅适用于单机部署** → **Mitigation**：全部文件读写均通过 `StorageProvider` 抽象隔离，后续阶段切换 MinIO/S3 只需新增实现类并替换依赖注入，业务路由与数据库结构无需改动。

## Migration Plan

1. 后端新增 `python-multipart` 依赖与配置项，生成并执行 `alembic upgrade head`（`0002_add_meetings_and_materials.py`）。
2. 启动时自动确保 `storage_local_dir` 目录存在。
3. 回滚策略：执行 `alembic downgrade 0001_init_users_and_pgvector` 即可回退新增的两张表，不影响阶段 0 `users` 表数据。
