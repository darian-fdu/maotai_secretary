# 贵州茅台「董秘」：财报问答 LoRA 微调

> 《学会使用大模型》第三周作业 · 方向 B（深度四·SFT 微调）

**一句话目标**：同一批财报，什么问题该建库、什么问题该微调——用「训练过/没训练过 × 原问法/换问法」四格对照，再加「A 的知识库 + 同一个小模型」把它量出来。

## 进度

- [x] **Step 0 立项**：目录、`git`、`.gitignore`（`.env` 与 PDF 不入库）
- [x] **Step 1 选公司、下财报**：贵州茅台 600519，6 份定期报告（5 份训练 + 1 份整份留出）
- [ ] **Step 2 提取 + 切块**（800 字/块、重合 120 字，带公司/报告/章节/页码；表格按行列还原）
- [ ] **Step 3 造问答 + 质检 + 人工抽检**（提问/作答/质检三个提示词 → 冻结评测集）
- [ ] **Step 4 LoRA 微调**（Colab 免费 T4，Qwen3.5-2B 4bit + LoRA）
- [ ] **Step 5 四格对照 + 「知识库 + 同一个小模型」对照**
- [ ] **Step 6 一页结论 PDF + 截图 + 提交**

## 数据：贵州茅台 6 份定期报告

来源：巨潮资讯网（cninfo.com.cn，上交所指定信息披露网站）。**PDF 不进仓库**，用脚本重新下载：

```bash
python scripts/download_reports.py          # 下载缺失的 PDF 并重建 manifest
python scripts/download_reports.py --list   # 只列出 cninfo 上的候选公告
```

| 文件 | 类型 | 披露日期 | 页数 | 提取字数 | 用途 |
|---|---|---:|---:|---:|---|
| `600519_2023_annual.pdf` | 2023 年年度报告 | 2024-04-03 | 143 | 168,653 | 训练 |
| `600519_2024_semi.pdf` | 2024 年半年度报告 | 2024-08-09 | 105 | 129,669 | 训练 |
| `600519_2024_annual.pdf` | 2024 年年度报告 | 2025-04-03 | 143 | 175,500 | 训练 |
| `600519_2025_semi.pdf` | 2025 年半年度报告 | 2025-08-13 | 103 | 111,565 | 训练 |
| `600519_2025_annual.pdf` | 2025 年年度报告 | 2026-04-17 | 143 | 154,457 | 训练 |
| `600519_2026_semi.pdf` | 2026 年半年度报告 | 2026-08-15 | 110 | 117,782 | **留出（没训练过）** |

- 6 份共 **747 页、约 85.8 万字**；均带文字层（近空白页 0）。
- 留出规则：**整份 2026 年半年度报告不进训练**，用来出「没训练过的事实 × 原问法/换问法」两格题。
- 完整元数据（公告 id、URL、sha256）见 [`data/reports/manifest.csv`](data/reports/manifest.csv)。

## 目录结构

```
scripts/download_reports.py   从巨潮下载 6 份报告 + 写 manifest（无需登录/密钥）
data/reports/manifest.csv     报告清单（PDF 本身在 .gitignore 里）
data/reports/*.pdf            下载的财报（不进仓库）
data/raw_text/                逐页抽取的文本（不进仓库）
data/chunks/                  切块结果（不进仓库）
data/dataset/                 训练/测试问答 JSONL
eval/                         评测脚本与对照表结果
notebooks/                    Colab 训练笔记本（Qwen3.5-2B QLoRA）
deliverables/                 一页结论 PDF、对照表截图
docs/                         路线图与抽检记录
```

## 环境

```bash
pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
```

- `.env` 放 DeepSeek key（从 `.env.example` 复制；**`.env` 已在 `.gitignore`**）。
- 训练在 Colab 上跑（免费 T4），见 `notebooks/`。

## 合规与安全

- 仓库、截图、notebook 输出里不出现任何 API key、密码、个人账号；`.env` 不入库。
- 财报原文来自公开披露，仅供课程学习；仓库只保留下载脚本与清单。
