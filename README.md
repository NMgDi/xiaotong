# 小通 · 文化语境本地化决策引擎 · v1.0.1（最终交付版）

> 文化翻译决策辅助平台 ｜ 挑战杯参赛项目
> 六大本地化领域 · 五维度评分 · Aixelá 保存/替代框架 · 冲突插槽人工决策

---

## 一、这是什么

「小通」把每一次文化翻译都变成一次**可解释的决策**：翻译时强制对齐项目术语库，
遇到双库译法冲突时给出「保守（Aixelá 保存）/ 替代（Aixelá 替代）」双候选供人工抉择，
译文产出后可一键 AI 五维评审（文化保真/可读性/社群契合/官方一致/风险规避），
再按维度权重定向优化——全程无「黑盒翻译」。

本包是**单机单服务交付版**：FastAPI 同源托管前端，双击即用，无需 Node.js、无需 conda、
无需数据库（默认使用内置演示术语库，31 条词条，支持真实写入）。

---

## 二、快速开始（三步）

1. 安装 [Python 3.10+](https://www.python.org/downloads/)（安装时勾选 **Add Python to PATH**，仅首次需要）
2. 双击 **`启动小通.bat`** 或 **`Start-XiaoTong.bat`**（两者内容完全相同，任选其一；若解压后文件名乱码，用后者。首次运行自动装依赖，约 1-2 分钟）
3. 浏览器自动打开本地服务地址，输入项目维护者提供的演示访问码后进入。

> macOS / Linux 用户运行 `启动小通.sh`（`bash 启动小通.sh`）。
>
> **不填 Qwen Key 也能跑**：未配置 Key 时走内置 GLM 桥接……
> 注意：GLM 桥接仅在 Z.ai 沙盒预览环境可用；**本地/服务器环境请按第三节填 Key**，
> 否则生成/评估/优化会提示模型不可达（术语库不受影响）。

---

## 三、填入你的 Qwen API Key（推荐，两选一）

**方式 A（推荐）：填入 `backend/generation/qwen_client_key.py`**

```python
DASHSCOPE_API_KEY = ""   ← 把阿里云百炼 Key 粘到引号里，保存，重启小通
```

**方式 B：环境变量 / `.env`**

编辑本目录 `.env`：`DASHSCOPE_API_KEY=sk-xxxx`，保存重启。

- Key 获取：阿里云百炼控制台 → API-KEY 管理 → 创建（形如 `sk-` 开头）
- **优先级：环境变量 > qwen_client_key.py > GLM 桥接兜底**
- 填了 Key 后自动切换 qwen-max 生成 + text-embedding-v4 术语语义检索；
  不填则术语检索使用本地 n-gram 字面向量（界面会如实标注当前模式）

---

## 四、给评审/演示者的三分钟流程

1. 进入后默认对话即「御赐金牌翻译决策」，点演示引导卡里的句子 **②「少侠留步！此人持有
   御赐金牌，见牌如见君，沿途州府不得刁难。」** → 点「发送」
   → 看右侧结果：`御赐金牌 → Imperial Golden Token`（项目库强制）与
   `沿途州府 → the prefectures along his route`（术语约束生效）
2. 点消息下 **「评估」→「开始评估」**：AI 五维评分（无依据的维度如实标注，不编造分数）
3. 点 **「优化」**：把「文化保真度」滑块从中拉到 **低** →「生成优化结果」
   → 译文会真实发生"去文化化"改写，change note 说明每处调整
4. 新建一句话试试冲突：输入 **「江湖路远，此去灭字堂凶多吉少。」** 发送
   → 右侧出现 ⚠ 冲突卡：项目库 `the 'Hall of Ending'` vs 通用库 `the 'Reaper's Den'`
   → 勾选候选 / 一键保守 / 一键替代 → 「确定」→ 新消息带策略徽章落进对话
5. 顶栏「项目」→ 术语库卡片 → 搜索「金牌」体验向量检索（99% 命中）；
   「新增术语」真实写入；把任意术语说明文本粘进「批量导入」→「交给小通整理」
   → AI 抽词候选 → 勾选写入
6. 左侧「＋ 新建对话 / 新建项目」：重命名、删除、切换分区（悬停条目出现 ✎ ✕）；
   刷新页面，对话与评分全部还在（localStorage 持久化）

---

## 五、目录结构

```
├─ 启动小通.bat            ← Windows 双击启动（9527 端口）
├─ Start-XiaoTong.bat      ← 同上，ASCII 文件名副本（解压乱码时用这个）
├─ Start-XiaoTong.bat      ← 同上，ASCII 文件名副本（解压乱码时用这个）
├─ Start-XiaoTong.bat      ← 同上，ASCII 文件名副本（解压乱码时用这个）
├─ 启动小通.sh             ← macOS / Linux 启动
├─ .env                    ← 环境变量（Key/数据库，可不填）
├─ backend/                ← FastAPI 后端（api / pipeline / generation / evaluation / terminology）
│  └─ generation/qwen_client_key.py   ← 你的 Qwen Key 填这里（方式A）
├─ frontend/index.html     ← 小通前端 v1.0.0（单文件，无构建依赖）
├─ db/                     ← 真实数据库建表/种子脚本（PostgreSQL + pgvector，可选）
└─ deploy/                 ← 云服务器部署套件（Caddyfile / systemd / 说明）
```

**架构与 Key 优先级**

```
浏览器 ─ /api/generate|evaluate|optimize|glossary/* ─ FastAPI(9527)
                                                      ├─ 有 Key → 阿里云百炼 qwen-max / text-embedding-v4
                                                      └─ 无 Key → GLM 桥接（仅 Z.ai 沙盒可用）
访问码双层拦截：页面门禁（本地由 FastAPI 承担）+ API 层 cookie 校验（HttpOnly，非明文）
```

---

## 六、常见问题

**Q：双击后窗口闪退/报 “[ERROR] Python was not found”？**
（v1.0.1 起启动脚本为纯英文提示，避免任何中文系统的编码乱码。）
装 Python 3.10+ 并勾选 Add Python to PATH；或用 `py -3` 手动验证安装。

**Q：启动报端口被占/页面打不开（Windows 10048）？**
Hyper-V/WSL 会保留一段动态端口区。管理员运行
`netsh interface ipv4 show excludedportrange protocol tcp` 查看；改用保留区外端口：
编辑 `启动小通.bat`（或 `Start-XiaoTong.bat`），把其中全部 4 处 `9527` 改成如 `9528` 后重新双击。

**Q：翻译/评估报“模型调用失败”？**
本地与自有服务器环境必须填 Qwen Key（见第三节）；GLM 桥接只在 Z.ai 沙盒预览环境存在。

**Q：想启用真实 PostgreSQL/pgvector 术语库？**
三步：装依赖 `"backend\.venv\Scripts\pip" install psycopg[binary]`；在 `.env` 填 `DATABASE_URL=postgresql://...`；运行 `db/` 下两个 SQL 脚本建库。不配置则始终使用内置演示术语库（31 条 + 用户新增持久化），服务照常运行。

**Q：术语库搜索“语义”不如预期？**
未配 Key 时是本地 n-gram 字面相似度（界面如实标注），搜词面（如「金牌」）命中很好；
填 Key 后自动升级 text-embedding-v4 语义向量。

**Q：数据存在哪里？**
对话与评分在浏览器 localStorage；新增术语在后端 `backend/terminology/user_added_terms.json`。
清空 localStorage = 恢复初始演示状态。

**Q：安全与防泄露？**
访问码 HttpOnly cookie（值非明文）+ API 层独立校验；前端禁右键/Ctrl+S（基础防泄露）。
正式对外前建议再加 HTTPS 与限流（见 deploy/部署说明.md）。

---

## 七、已知边界（如实说明）

- 背景文档上传、拖入已有译文、风格指南自定义规则为**诚实占位**（点击有明确提示，不伪造功能）
- 官方术语一致性维度：当前版本评分引擎不直接比对术语库，无依据时如实输出「无依据」
- 真实 PostgreSQL/pgvector 链路已预留（db/ 建表脚本 + repository 自动切换），演示默认走内置库
- GLM 桥接输出偶有措辞毛刺（如冠词重复），已在后端做确定性去重，Qwen 路径无此问题
