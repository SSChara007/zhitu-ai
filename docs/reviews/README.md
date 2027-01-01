# v3.0.0 评审证据归档（2027-01-02）

评价对象统一为 **HEAD `d45bc63`**（v3.0.0 候选，2027-01-02 02:00 构建的 exe 82,098,331 字节）。
三份文件来源不同、互不代替：

| 文件 | 作者 / 方式 | 结论 |
|---|---|---|
| `v3.0.0-maintainer-evaluation.md` | 维护者本人 | A-（约 8/10）；同时列出维护债与已知限制 |
| `v3.0.0-independent-review-cc.md` | 独立评审者（`claude --bare`、全新会话、只读、极简提示词，仅给仓库路径） | A-（约 8/10），无 P0；3 个 P1 + 7 个 P2；**评审原文未改动** |
| `v3.0.0-pre-release-total-review.md` | 总项目审核员（只读核验，实际重跑测试） | 代码 A-（8.0）/ 发布就绪 B+；建议冻结功能、闭合发布清单后打 tag，结构债留 v3.1 |

## 收口标准（与评审者一致）

- 不再以「评审再无发现」为终点；分数在 7.5–8.0 之间波动属正常。
- 阻断只认三类：① 密钥 / 隐私泄露；② 默认流程可达的数据写错；③ 上一批修复的回归。
- 本版本已通过的阻断检查见 `docs/HANDOFF.md` 第 60 条（收口决定 + 已知限制）。
- 下一轮评审的触发条件：新功能 / 结构变更 + v3.1 计划。

## 独立评审的一次性复现方式

``powershell
 = [Environment]::GetEnvironmentVariable('DEEPSEEK_API_KEY','Machine')
https://api.deepseek.com/anthropic = [Environment]::GetEnvironmentVariable('ANTHROPIC_BASE_URL','Machine')
deepseek-chat = [Environment]::GetEnvironmentVariable('ANTHROPIC_MODEL','Machine')
Get-Content prompt.txt -Raw | claude --bare -p --output-format text --permission-mode plan --allowedTools 'Read,Grep,Glob'
``

提示词只有：仓库路径、只读约束、输出格式（1200~2000 字，四节：总体判断 / 做得好的 / 主要问题 P0-P2 带文件:行号 / 优化建议 ≤8 条）。**不提供**项目简介、最近改动、关注点。
