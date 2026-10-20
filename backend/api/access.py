"""
api/access.py

2026-09-09 交付版新增：访问码拦截层（双层校验的第二层）。

背景：演示环境通过访问码保护——访问码 = xiaomeixiaotong。
- 第一层：沙盒预览由 Next.js middleware 校验（页面与 API 双拦）；
- 第二层：本文件在 FastAPI 侧独立校验同一个 HttpOnly cookie，
  即使请求绕过 Next.js 代理直连后端（如 Caddy XTransformPort 直通），
  没有合法 cookie 依然 401。

cookie 设计：
- 名称 xiaotong_access；值不是访问码明文，而是
  sha256("xiaomeixiaotong|xiaotong-access-v1") 的十六进制——
  cookie 泄露不等于访问码泄露。
- HttpOnly + SameSite=Lax + Path=/ + 30 天有效。
"""

import hashlib
from typing import Optional

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict

ACCESS_CODE = "xiaomeixiaotong"
COOKIE_NAME = "xiaotong_access"
COOKIE_MAX_AGE = 30 * 24 * 3600  # 30 天


def _expected_token() -> str:
    return hashlib.sha256(f"{ACCESS_CODE}|xiaotong-access-v1".encode()).hexdigest()


# 预计算常量：与 Next.js middleware 中硬编码的值一致（改访问码时两处同步改）
ACCESS_TOKEN = _expected_token()


def get_valid_token() -> str:
    return ACCESS_TOKEN


def require_valid_access(request: Request) -> None:
    """
    FastAPI 依赖：校验访问 cookie。挂在 /api/generate、/api/evaluate、
    /api/optimize、/api/glossary/* 上，业务路由零改动获得保护。
    """
    token: Optional[str] = request.cookies.get(COOKIE_NAME)
    if not token or token != ACCESS_TOKEN:
        raise HTTPException(
            status_code=401,
            detail="访问码未验证或已失效——请刷新页面重新输入访问码。",
        )


class VerifyAccessRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    code: str = ""


# ---------------------------------------------------------------------------
# 访问码验证路由（本层自身的入口，不套 require_valid_access）
# ---------------------------------------------------------------------------

router = APIRouter(prefix="/api", tags=["access"])


@router.post("/verify-access")
def verify_access(request: VerifyAccessRequest, response: Response) -> dict:
    """校验访问码；正确则种下 HttpOnly cookie（两层校验共用同一枚 cookie）。"""
    if request.code != ACCESS_CODE:
        # 轻微延迟，拖慢暴力枚举（演示级防护，认真防爆破应上限流）
        import time
        time.sleep(0.6)
        raise HTTPException(status_code=401, detail="访问码不正确，请重新输入。")

    response.set_cookie(
        key=COOKIE_NAME,
        value=ACCESS_TOKEN,
        max_age=COOKIE_MAX_AGE,
        httponly=True,
        samesite="lax",
        path="/",
    )
    return {"ok": True}


@router.get("/access-status")
def access_status(request: Request) -> dict:
    """前端可选探测：当前 cookie 是否已通过本层校验。"""
    token = request.cookies.get(COOKIE_NAME)
    return {"ok": bool(token and token == ACCESS_TOKEN)}


# ---------------------------------------------------------------------------
# 本地访问页（FastAPI 单服务模式 · GET / 无合法 cookie 时返回）
# 沙盒模式页面由 Next.js 提供（public/access.html），本页仅用于
# 双击启动 .bat 的本地部署形态——两页视觉一致、行为一致。
# ---------------------------------------------------------------------------

ACCESS_PAGE_HTML = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>小通 · 访问验证</title>
<style>
  * { margin:0; padding:0; box-sizing:border-box; }
  body { min-height:100vh; display:flex; align-items:center; justify-content:center;
         background:#f7f4ee; font-family:"Noto Serif SC","Songti SC",serif; color:#2b2620; }
  .card { width:min(420px, 92vw); background:#fffdf8; border:1px solid #e3dccb;
          border-radius:14px; padding:44px 38px; box-shadow:0 18px 50px rgba(60,50,30,.10); }
  .logo { font-size:30px; letter-spacing:12px; font-weight:700; text-align:center; }
  .sub { font-size:12px; color:#8a8272; text-align:center; margin:10px 0 30px; letter-spacing:2px; }
  label { display:block; font-size:13px; color:#5a5344; margin-bottom:8px; letter-spacing:1px; }
  input { width:100%; padding:12px 14px; font-size:15px; border:1px solid #d8d0bc;
          border-radius:8px; background:#fff; outline:none; letter-spacing:2px; }
  input:focus { border-color:#a8863d; }
  button { width:100%; margin-top:18px; padding:12px; font-size:15px; letter-spacing:6px;
           color:#fff; background:linear-gradient(135deg,#2b2620,#4a4030);
           border:none; border-radius:8px; cursor:pointer; }
  button:hover { background:linear-gradient(135deg,#3a332a,#5a4e3a); }
  button:disabled { opacity:.6; cursor:wait; }
  .err { min-height:18px; margin-top:12px; font-size:12.5px; color:#a94442; text-align:center; }
  .note { margin-top:26px; font-size:11.5px; color:#a29a88; line-height:1.8; text-align:center; }
</style>
</head>
<body>
  <div class="card">
    <div class="logo">小 通</div>
    <div class="sub">文化语境本地化决策引擎 · 演示环境</div>
    <label for="code">请输入访问码</label>
    <input id="code" type="password" autocomplete="off" autofocus
           placeholder="●●●●●●●●" onkeydown="if(event.key==='Enter')submitCode()">
    <button id="btn" onclick="submitCode()">进 入</button>
    <div class="err" id="err"></div>
    <div class="note">本演示环境受访问码保护，请向项目方获取授权</div>
  </div>
<script>
  async function submitCode() {
    const btn = document.getElementById('btn');
    const err = document.getElementById('err');
    const code = document.getElementById('code').value.trim();
    if (!code) { err.textContent = '请输入访问码'; return; }
    btn.disabled = true; err.textContent = '';
    try {
      const resp = await fetch('/api/verify-access', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ code })
      });
      if (resp.ok) { location.href = '/'; return; }
      const j = await resp.json().catch(() => ({}));
      err.textContent = j.detail || '访问码不正确，请重新输入。';
    } catch (e) {
      err.textContent = '服务暂不可达，请确认小通已启动。';
    }
    btn.disabled = false;
  }
</script>
</body>
</html>"""
