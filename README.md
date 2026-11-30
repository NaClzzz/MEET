# MEET Agent 智能会议纪要与问答助手

当前处于阶段 0（项目骨架与环境打通）：已完成本地 PostgreSQL 17（`pgvector`）+ Redis 容器编排、FastAPI + SQLAlchemy 2.0 异步后端与轻量 JWT 演示鉴权，以及 Vite+ + React + TypeScript + Tailwind CSS v4 + shadcn/ui 三视图前端骨架。

## 本地启动

### 1. 启动基础设施

```bash
docker compose up -d
docker compose ps
```

### 2. 启动后端（`backend/`）

```bash
cd backend
uv sync --python 3.12
uv run alembic upgrade head
uv run uvicorn app.main:app --reload --port 8000
```

后端健康检查：`http://127.0.0.1:8000/health`  
内置演示账号：`linchuan` / `demo1234`（林川）、`chenmo` / `demo1234`（陈默）

### 3. 启动前端（`frontend/`）

```bash
cd frontend
pnpm install
vp dev
```

前端访问地址：`http://localhost:5173`（`/api` 与 `/health` 自动代理至 `127.0.0.1:8000`）。

## 常用检查

```bash
# 后端测试
cd backend && uv run pytest -v

# 前端校验与构建
cd frontend && vp check && vp build
```
