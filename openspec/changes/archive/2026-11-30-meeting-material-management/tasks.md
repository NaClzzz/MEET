# Tasks

## 1. 后端配置、依赖与数据库迁移

- [x] 1.1 在 `backend/pyproject.toml` 中添加 `python-multipart` 依赖并同步 `uv` 虚拟环境，验证 `uv run python -c "import multipart"` 可正常执行
- [x] 1.2 扩展 `backend/app/core/config.py`（增加 `storage_local_dir`、`max_media_upload_bytes`、`max_markdown_upload_bytes`、`material_token_expire_minutes`），同步更新 `.env.example` 与 `.gitignore`（忽略 `backend/storage/`），验证配置类可正常加载默认值
- [x] 1.3 新增 `backend/app/models/meeting.py` 与 `backend/app/models/material.py` ORM 模型并在 `alembic/env.py` 中导入，生成并执行 `0002_add_meetings_and_materials.py` 迁移，验证 `alembic upgrade head` 成功创建 `meetings` 与 `materials` 表及外键/索引

## 2. 后端文件存储抽象与短效访问票据

- [x] 2.1 在 `backend/app/providers/storage.py` 中实现 `StorageProvider` 抽象接口与 `LocalStorageProvider`（含路径穿越防护、1MB 分块流式写入、超限中止并清理临时文件、以及按 `storage_key` 删除），并编写单元测试验证同名防覆盖、路径安全和超限清理逻辑通过
- [x] 2.2 在 `backend/app/core/security.py` 中新增 `create_material_access_token` 与 `verify_material_access_token`，并在 `get_current_user` 中显式拒绝 `typ == "material_access"` 的票据，补充单元测试验证票据过期、跨资料 `mid` 校验失败及禁止用于 `/auth/me`

## 3. 后端会议与资料管理接口

- [x] 3.1 实现 `backend/app/schemas/meeting.py`、`backend/app/services/meeting_service.py` 与 `backend/app/api/v1/meetings.py`（列表含 `q` 关键词筛选与 `material_count`、新建、详情、局部编辑、`DELETE` 级联清理），注册至 `api_router`；编写 `pytest` 测试验证 CRUD、时间顺序校验 `422` 及林川/陈默跨用户访问返回 `404`
- [x] 3.2 实现 `backend/app/schemas/material.py`、`backend/app/services/material_service.py` 与 `backend/app/api/v1/materials.py`（列表、流式上传与扩展名/体积校验、删除、签发短效访问票据、`GET /materials/{id}/content` 支持 `HTTP Range` 与 `download=true`），注册至 `api_router`；编写 `pytest` 测试验证上传成功/拒收/超限 `413`、Range 请求 `206`、下载头、级联删除文件清理及跨用户 `404`

## 4. 前端依赖、基础组件与账号缓存隔离

- [x] 4.1 在 `frontend/` 安装 `react-markdown` 与 `remark-gfm`，通过 `pnpm dlx shadcn@latest add dialog textarea label` 补充 Base UI 组件并修正可能生成的 `import { cn } from "cn"` 为 `@/lib/utils`，验证未引入 `radix-ui` 且 `vp check` 通过
- [x] 4.2 在 `frontend/src/features/auth/api.ts` 与 `AccountSwitcher.tsx` 中确保登录、切换演示账号与退出登录时调用 `queryClient.clear()`，验证切换账号后不会残留上一账号缓存

## 5. 前端会议工作台与资料管理界面

- [x] 5.1 新增 `frontend/src/types/meeting.ts`（含类型/接口用途注释）与 `frontend/src/features/meetings/api.ts`，封装会议与资料的 `ky` 请求及 TanStack Query Hooks，验证 `tsc --noEmit` 无类型错误
- [x] 5.2 实现左侧会议列表（关键词搜索、新建会议 `Dialog`、选中切换与账号变更自动重置选中态）及右侧头部与「信息编辑」Tab（`react-hook-form + zod` 表单保存与删除确认 `Dialog`），验证可完成新建、搜索、编辑与删除会议
- [x] 5.3 实现「资料管理」Tab（音视频/Markdown 上传、列表展示、查看弹窗内嵌 `<audio>`/`<video>` 播放与 `react-markdown` 渲染预览、带原始文件名的下载、删除资料），并保持「转写任务」与「会议纪要」Tab 为清晰占位，验证 `vp check` 与 `vp build` 全部通过

## 6. 端到端集成验证

- [x] 6.1 启动数据库与前后端服务，分别运行 `backend` 全量 `pytest` 与 `frontend` `vp check && vp build`，全部通过
- [x] 6.2 使用「林川」和「陈默」演示账号完成端到端人工核验：创建会议 → 上传音频/视频/Markdown → 在线播放（含拖动进度条）与 Markdown 渲染预览 → 下载与删除 → 切换账号确认数据完全隔离且无缓存闪烁
