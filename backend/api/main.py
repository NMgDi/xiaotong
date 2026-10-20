"""
api/main.py

FastAPI 应用入口，挂载各路由模块。
对照文档：小通 · 后端文件总览清单.docx → 模块6 API 路由层

路由挂载情况（2026-09-09 交付版）：
- routes_generate.py（生成入口 /api/generate）—— 已实现，含术语自动识别
- routes_eval_opt.py（评估 /api/evaluate、优化 /api/optimize）—— 已实现，
  生成/评估/优化三个入口全部真实可用
- routes_glossary.py（术语检索 /api/glossary/search、新增 /api/glossary/add、
  LLM 抽词 /api/glossary/extract）—— 本轮新增，术语库演示子集真写入/真检索
- access.py（访问码验证 /api/verify-access）—— 本轮新增，双层拦截的
  FastAPI 侧实现（cookie 校验依赖挂在全部业务 API 上）

仍未实现（诚实边界，保持占位）：
- routes_glossary 完整 CRUD（删除/编辑/状态流转）、routes_project.py
  （项目背景/风格指南读写）——依赖数据库 schema 落地与真实数据，
  术语库当前以"内置演示库 + 用户写入持久化"运行，不影响主链路

本轮同时提供：
- CORS 中间件：允许前端在开发场景下跨域调用
- 前端静态页托管：GET / 返回 frontend/index.html，前后端同源部署；
  无合法访问 cookie 时返回访问码页（本地单服务形态的门禁）
- .env 加载：启动时自动读取项目根目录 .env（DASHSCOPE_API_KEY /
  DATABASE_URL），密钥不进代码、不进 git
"""

import os
from pathlib import Path

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse

from api.routes_generate import router as generate_router
from api.routes_eval_opt import router as eval_opt_router
from api.routes_glossary import router as glossary_router
from api.access import (
    router as access_router,
    require_valid_access,
    ACCESS_TOKEN,
    ACCESS_PAGE_HTML,
)

# ---- .env 加载（密钥统一从这里进环境变量，代码里永不硬编码）----
# 路径基准：backend/ 的上一级，即项目根目录
_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
load_dotenv(_PROJECT_ROOT / ".env")

app = FastAPI(
    title="小通 API",
    description="文化语境本地化决策引擎 · 后端服务",
    version="1.0.0",
)

# ---- 访问码双层校验（第二层）：业务 API 全部要求合法访问 cookie ----
# generate / evaluate / optimize / glossary 均挂依赖；access 路由自身
# （verify-access / access-status）不挂，否则先有鸡还是先有蛋。
app.include_router(generate_router, dependencies=[Depends(require_valid_access)])
app.include_router(eval_opt_router, dependencies=[Depends(require_valid_access)])
app.include_router(glossary_router, dependencies=[Depends(require_valid_access)])
app.include_router(access_router)

# ---- CORS：前端单独打开（file:// 或另一端口）时也能调用本服务 ----
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ---- 前端静态页（同源部署 + 门禁）----
_FRONTEND_INDEX = _PROJECT_ROOT / "frontend" / "index.html"


@app.get("/")
def serve_frontend(request: Request):
    """
    前后端同源部署：预览地址直接打开就是小通前端页面。
    无合法访问 cookie 时返回访问码页（本地单服务形态的门禁——
    沙盒预览形态下页面门禁由 Next.js middleware 承担，两层独立生效）。
    """
    token = request.cookies.get("xiaotong_access")
    if token != ACCESS_TOKEN:
        return HTMLResponse(ACCESS_PAGE_HTML, status_code=200)

    if not _FRONTEND_INDEX.exists():
        return {"error": "frontend/index.html 不存在，请检查部署目录结构"}
    return FileResponse(_FRONTEND_INDEX, media_type="text/html; charset=utf-8")


@app.get("/health")
def health_check():
    """最基础的健康检查，供部署环境探活/看门狗用，不涉及任何业务逻辑"""
    return {
        "status": "ok",
        "dashscope_configured": bool(os.environ.get("DASHSCOPE_API_KEY")),
        "database_configured": bool(os.environ.get("DATABASE_URL")),
    }
