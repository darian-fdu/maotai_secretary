# Colab 训练（Step 4）

`maotai_secretary_lora_colab.ipynb` —— Qwen3.5-2B（4bit）· unsloth LoRA · 免费 Colab T4
配置按课件基线：**r=16 · 3 轮 · lr=2e-4**（bs=2 × grad_accum=4，warmup 5，adamw_8bit，linear，seed 3407，全部线性层）。

## 上传到 Colab 前要准备的两个文件（都在 `data/dataset/`）

- `train_qa.jsonl` —— 350 条训练问答（5 份训练报告；已人工抽检）
- `eval_frozen.json` —— 104 条冻结评测题（`train_original` 25 / `train_paraphrase` 25 / `holdout_original` 27 / `holdout_paraphrase` 27）

**不要**上传 `holdout_qa.jsonl` 用于训练（2026 半年报的题只用于 T2 评测）。

## 步骤

1. [Google Colab](https://colab.research.google.com) → File → Upload notebook → 选 `maotai_secretary_lora_colab.ipynb`
2. Runtime → Change runtime type → **T4 GPU** → Save
3. Runtime → **Run all**；到「上传数据」那格会弹文件选择框，选上面两个文件
4. 结束后自动下载 5 个文件 → 放回本机仓库 `eval/colab_outputs/`：

| 文件 | 用途 |
|---|---|
| `eval_pre.jsonl` | 104 题 × **训练前** 的回答（Step 5 四格的"训练前"列） |
| `eval_post.jsonl` | 104 题 × **训练后** 的回答（Step 5 四格的"训练后"列） |
| `loss_history.json` | 训练 loss 记录（每一步） |
| `loss_curve.png` | loss 曲线图（放报告） |
| `maotai_lora_adapter.zip` | LoRA adapter（r=16）+ tokenizer |

## notebook 里做了什么

1. 装 unsloth；加载 `unsloth/Qwen3.5-2B`（4bit，dtype=None → T4 上 fp16）
2. **微调前**：冻结的 104 题全部生成答案 → `eval_pre.jsonl`（前 3 题打印出来看，对应课件"微调前问三题"）
3. 加 LoRA（r=16, α=16, q/k/v/o + gate/up/down）
4. 组装训练文本（Qwen chat 模板：system 董秘口径 + user 问题 + assistant 答案），`train_on_responses_only` 只在回答上算 loss
5. SFTTrainer：3 轮、lr 2e-4、bs 2 × 累积 4、warmup 5、adamw_8bit、linear、seed 3407
6. 训练 → `loss_history.json` + `loss_curve.png`
7. **微调后**：同一套 104 题再答一遍 → `eval_post.jsonl`；打印带页码引用率
8. 保存 adapter → zip → `files.download`

## 可能遇到的小坑

- **Qwen3.5 需要较新的 unsloth / transformers**：安装格已 `--upgrade unsloth unsloth_zoo`；若报 transformers 版本错误 → `!pip install -U transformers` 后重启运行时再 Run all。
- **unsloth 返回 processor 而不是 tokenizer**（Qwen3.5 是视觉-语言统一模型）：notebook 里已自动取 `.tokenizer`。
- **免费 T4 显存**：4bit 2B 峰值约 4–6 GB（课件测到 3–3.9 GB）；若 OOM → 重启运行时从头跑。
- 生成用贪心解码（`do_sample=False`），答案可复现。
- 评测时**不给原文、不给页码**（考的是权重里记住了什么）。

## Step 5 知识库对照：`maotai_rag_baseline_colab.ipynb`

同一个 Qwen3.5-2B（未微调基座）+ BM25 检索 top-5 原文片段（A 的知识库）：
上传 `eval/rag_prompts.jsonl`（由 `python scripts/build_rag_prompts.py` 生成）→ 生成 → 下载 `eval_rag.jsonl` → 放回 `eval/colab_outputs/`。
