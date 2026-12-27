# 运营星智能体系统（个人复现）

> 个人复现项目：本仓库为作者个人复现实现，用于学习与作品展示，不包含任何公司代码与数据。

多智能体运营系统：定时自动化发布、浏览互动、回复与数据采集，配合运营对话工作台。

## 架构

- **后端** `backend/`：FastAPI + Celery + Redis，LangGraph 路由编排多智能体任务，调度与审批控制
- **前端** `frontend/`：Vue 3 + TypeScript + ECharts 运营工作台
- **工具** `tools/`：浏览器自动化技能（Selenium / BitBrowser / Edge CDP）、多账号互动与回复工具
- **基础设施** `infra/`：Prometheus 监控与本地服务编排
- **部署**：`docker-compose.yml` 一键编排，详见 `DEPLOYMENT.md`

## 快速开始

```powershell
conda env create -f environment.yml
cd backend
Copy-Item .env.example .env
uvicorn app.main:app --reload
```

前端：

```powershell
cd frontend
npm install
npm run dev
```

真实账号配置与密钥通过本地 `.env` / 配置文件注入，仓库内仅保留模板。
