"""
evaluation 模块 · AI 评审层

对照后端清单里"评估（AI评审）"链路：
- evaluator.py  —— 五维评分 + 逐维详情（对接前端 viewEval / runEvalReport）
- optimizer.py  —— 按权重调整重新生成（对接前端 viewOptimize / showOptimizeResult）

这两个模块与 pipeline/orchestrator.py（生成链路）平行，复用同一个
qwen_client.py 调用封装，不引入新的模型调用方式。
"""
