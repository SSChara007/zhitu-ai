# 职途 AI —— 大学生求职面试与简历优化 Agent

> 本地单用户、服务端渲染的求职 Agent：简历诊断 → 岗位匹配 → 自适应追问面试 → 评估报告 → 简历优化。跑在 `127.0.0.1`，无账号、无云端服务、无遥测；**本地优先，但不是在离线跑**——简历、JD 与面试作答的正文会发送给你自己配置的模型接口。

[![Version](https://img.shields.io/badge/version-3.1.0-blue.svg)](docs/RELEASE.md)
[![Release](https://img.shields.io/badge/release-v3.0.0-2ea44f.svg)](https://github.com/SSChara007/zhitu-ai/releases/tag/v3.0.0)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.10%2B-blue.svg)](https://www.python.org/)

英文版见 [`README.md`](README.md)；分层规则、请求链路、逐文件职责表见 [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md)。

---

## 三张能力标签（也是答辩顺序）

1. **追问五层，不是一问一答。**
   每答完一题，模型只做一个小判断：这个回答够不够具体，还有没有值得深挖的点？**深度模式最多追问 5 轮**，回答站得住就提前收尾；**快速模式最多 1 轮**。用户可以随时说“够了，进入下一题”。判断逻辑在 `services/interview.decide_followup()`，状态迁移在 `services/interview_flow.py`，两者都不长在 Flask 路由里。每条追问下面会写一句「为什么问这个」（你上一句里缺了什么：没说结果 / 没有数字 / 回避了冲突…）；收尾时也会说清理由（「你补上了动作和结果，够具体了」/「已经追问到上限（5 轮）」/「你点了「够了」」）。这两句来自同一次判定调用的 `why` / `reason` 字段，模型没给就不显示、不编。
2. **数据不出本机——只有一处明确例外。**
   上传文件在内存里解析，不写临时文件；落盘只有 API Key、用户主动改过的知识库、显式勾选的面试复盘、自动追加的分数轨迹四类，复盘和轨迹都只收白名单字段、**不含简历正文**。例外写在这里也写在代码里：简历 / JD / 作答正文会发给你自己配置的模型接口，未脱敏。除此之外没有账号、遥测、CDN 或第三方脚本。
3. **从简历到复盘的闭环。**
   上传 → 诊断 → 匹配 → 面试 → 报告 → 优化 → 复盘。报告不只给分数：首屏固定 3 条“下一步”，每题可继续“深度训练”，示范回答按需生成；面试复盘和分数轨迹让“下一次有没有进步”可验证。老手还可以跳过简历和 JD，直接进训练场一题一题刷。

另外两处容易被忽略的差异：

- **出题不是纯自由生成，而是“题库打底 + 模型个性化 + 校验”。** 12 道稳定骨架负责“问什么”（题型 / 考察点 / 追问方向），模型只负责改写成贴合这份简历和这个岗位的问法；改写结果还要过黑名单、8–80 字长度、重复题校验，不合格先补生成一次，再不合格就回退骨架。这样质量有下限，不会时而冒出“请介绍一下你自己”。
- **报告的三条动作由规则算，不再多调一次模型。** 最低分题 → 共性短板 → 提升方向，顺序固定、结果可复现；评估本身已经要等 10–15 秒，报告页不应该再插一次模型调用。

---

## 两个入口

### 入口一：完整五步主流程

顶部步骤条按五步记录完成态；评估报告在“模拟面试”这一步里产出，最后一步是简历优化。

| 步骤 | 做什么 |
|---|---|
| **1. 上传简历** | 粘贴文本，或上传 PDF / DOCX / TXT。文件在内存中解析；超长或格式不支持会给可读提示。 |
| **2. 简历诊断** | 输出评分与问题清单（缺量化 / 排版 / 关键词 / 表达），每条带原文引用与可执行建议。 |
| **3. 岗位匹配** | 让 AI 按简历推荐方向和岗位、生成「典型要求」（可改），或自己上传/粘贴真实 JD；得到匹配度、缺失关键词与改进方向。 |
| **4. 模拟面试** | 生成 6 道针对性问题（行为面 / 专业面 / 压力面各 2 道），一题一题作答并接受自适应多轮追问；全部处理完后生成逐题点评、表达与逻辑分析、专业建议和总分。 |
| **5. 简历优化** | 一键重写关键段落，导出 `.txt` / `.docx` / `.pdf`。 |

报告页还提供：

- **三条下一步**：最低分题、跨题共性短板、报告里的第一条提升方向；位置固定，方便对照。
- **逐题深度训练**：说出你对这道题的困惑，模型把这一类题讲透。
- **按需示范回答**：点开某题才生成，避免一次评估吐 2000+ token。
- **可选本机复盘**：勾选后才写入本机，之后可在复盘页逐条或全部删除。

### 入口二：训练场 `/train`

不需要简历，也不需要 JD。选方向（或不选、随机抽），答一题，最多 5 轮追问，收尾后看示范，再决定“再来一遍”还是“换一题”。

训练场状态只写 `data["trainer"]`；报告页的深度训练聊天记录写 `data["train"]`——只差一个字母，但是两套完全独立的生命周期。

### 辅助页面

- `/progress`：五步进度时间线，已完成的步骤直接回看结果，不重复调模型。
- `/interview/history`：本机面试复盘 + 分数轨迹；两个文件可以分别清空。
- `/kb`：可视化编辑三份本地语料（简历硬伤 / JD 关键词 / 高频面试题）。
- `/health`：用一句话检查模型是否连通，缺 Key / 余额 / 网络问题都有白话解释。
- `/`：每日求职技巧轮播、双入口，以及首次运行的 API Key 设置（三步拿 Key 引导 + 不用 Key 的「示例体验」入口）；有 Key 时显示余额（DeepSeek 官网 / 硅基流动）。
- `/example`：不用 Key、不用上传的「示例体验」——一份手写样例：简历诊断 + 模拟面试追问。

---

## 怎么搭的

```mermaid
graph TD
  B["浏览器<br/>服务端渲染页面"] --> T["页面层 · templates/<br/>Jinja2，无前端框架"]
  T --> W["控制器层 · web/ + routes_analyze.py<br/>解析请求 → 调服务 → 渲染/重定向"]
  W --> S["领域层 · services/<br/>状态机、LLM 编排、规则推导"]
  W --> M["进程内会话<br/>_SESSIONS，30 分钟 TTL"]
  W --> D["数据层 · store/<br/>本机 JSON 原子读写"]
  S --> L["外部 · llm.py<br/>用户数据的唯一出站：用户配置的模型"]
  W --> I["外部 · services/intel.py<br/>仅开发者端 · 公开求职/职场来源（免登录）"]
  S --> K["knowledge_base/*.json<br/>题库 / 关键词 / 硬伤"]
  D --> F["%USERPROFILE%/.zhitu_ai/<br/>config.json · history.json · trail.json"]
```

三句话记住改动该放哪：

- **页面层**是服务端渲染的 Jinja2，没有前端构建步骤，也没有 JavaScript 框架。
- **控制器层**（`web/*.py`）只做“解析请求 → 调服务 → 渲染或重定向”。“再追问一轮还是进入下一题”这类状态迁移在 `services/`。
- **领域层**（`services/`）只操作普通 dict，可以脱离 Flask 单测；`store/` 负责本机持久化；`app.py` 只负责组装、注入共享对象和端口自检。

完整的分层规则、`POST /interview/answer` 的逐步链路、每个文件的职责和行数，都在 [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md)。

<img src="docs/screenshots/architecture.png" alt="分层架构" width="900"/>

图里每个模块都是真实存在的文件，行数也是实测的。

---

## 架构决策

1. **依赖注入，禁止 `from app import ...`。**
   `python app.py` 时入口模块名是 `__main__`；路由里再 `import app` 会让 `app.py` 以 `app` 模块名再执行一遍，产生两份 `_SESSIONS`。路由写一份、`context_processor` 读另一份，顶部步骤条就永远读不到完成态。现在由 `app.py` 组装 `_APP_DEPS`，每个路由模块通过 `register(app, deps)` 拿到同一份会话和同一把锁。

2. **SSE 流式已经接到报告页；面试答题仍是同步页。**
   `llm.chat_stream()` 现在用在报告页的「看示范」「深度训练」上（`/report/answer/<qid>/stream`、`/report/train/<qid>/stream`，前端用 `ZT.streamSSE` 逐块显示；本地首块约 3~4 秒出现，不再等整段返回再补打字机）。这两个流程不需要切换页面状态，所以避开了之前「流结束后没切状态」的问题。
   面试答题（`/interview/answer_stream`）继续走同步页：那个接口是「同步判定完再整块吐」，没有逐字收益，切换状态还要整页重渲染——2027-01-01 决定不接。

3. **缓存按会话隔离，而且只缓存判定型动作。**
   `extract` / `diagnose` / `match` / `questions` / `answer` 的输入相同、输出应稳定，才进缓存；键是 `sha256(action + 规范化输入 + 模型名)`，换模型或改一个字就 miss。`optimize` / `build` 这类改写动作永不缓存——用户改一个字就必须重算。单会话最多 32 条，随 30 分钟会话一起回收；会话过期和真实失效时都会调用 `cache_util.drop_sid()`，不留孤儿缓存。

4. **面试复盘和分数轨迹拆成两个文件，不用 SQLite。**
   `history.json` 最多 20 条，存题目 / 作答 / 评分 / 点评；`trail.json` 最多 500 个点，只存分数 / 时间 / 类型 / 可选岗位名（诊断时为空）。拆开的直接好处是：清空分数不会删掉复盘，清空复盘也不会删掉成长曲线；画曲线时不必把作答正文一起读进来。单用户本机应用用“先写 `.tmp` 再 `os.replace`”的原子 JSON 就够了，引入数据库只会多一层依赖和锁面。

5. **只监听 `127.0.0.1` 是架构约束，不是部署选项。**
   应用没有账号、没有登录、没有多租户：浏览器 Cookie 里只有一个随机 `sid`，`_SESSIONS` 是进程级 dict。把端口暴露到公网，拿到 `sid` 的客户端就能读到对应会话。它服务的前提就是“一台电脑、一个用户、一个浏览器会话”；要上公网必须先补身份与授权层。

6. **报告先出，范文后生成。**
   以前一次要求 6 题各 200 字范文，评估要 40 秒以上。现在评估提示词明确禁止输出 `model_answer`，报告约 10–15 秒先出来；用户点开某题时才走 `/report/answer/<qid>` 单独生成。报告里的三条下一步也用规则推导，不再多调一次模型。

---

## 快速启动

### 环境要求

- Python 3.10+
- 以下任一服务商的 API Key：
  - **硅基流动**（默认；有免费额度）：[cloud.siliconflow.cn](https://cloud.siliconflow.cn/)
  - **DeepSeek 官网**：[platform.deepseek.com](https://platform.deepseek.com/api_keys)
  - **智谱 GLM**：[open.bigmodel.cn](https://open.bigmodel.cn/usercenter/apikeys)
  - **Kimi（月之暗面）**：[platform.moonshot.cn](https://platform.moonshot.cn/console/api-keys)
  - **通义千问（阿里云百炼）**：[bailian.console.aliyun.com](https://bailian.console.aliyun.com/?apiKey=1)
  - 其它任意 OpenAI 兼容平台：首页「换平台」里选「其它平台」，自己填地址与模型名

### 安装与启动

```bash
git clone https://github.com/SSChara007/zhitu-ai.git
cd zhitu-ai

python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
# 可复现（与发布 exe 同一套依赖版本）: pip install -r requirements.lock

# 方案 A：硅基流动
export SILICONFLOW_API_KEY=sk-xxxx        # Windows: set SILICONFLOW_API_KEY=sk-xxxx

# 方案 B：DeepSeek 官网
# export DEEPSEEK_API_KEY=sk-xxxx
# export ZHITU_PROVIDER=deepseek

python app.py
```

浏览器打开 <http://127.0.0.1:5000>。5000 被占用时会在 5000–5019 内自动向后找，并在页脚显示实际端口。

> **启动时没有 Key？** 首页会显示设置框。Key 只写入 `%USERPROFILE%\.zhitu_ai\config.json`（Windows）或 `~/.zhitu_ai/config.json`，不写进源码、不上传。首页设置框跟随 `ZHITU_PROVIDER` 选择的服务商（默认硅基流动）；如果要走 DeepSeek 官网，请在首次启动前设置这个变量。

### 五分钟跑通

项目自带五套「简历 + JD」样例（另附一个测试上传 PDF），不需要准备真实素材：

1. 首页 →「上传简历」→ 粘贴 `examples/sample_resume.txt`（或上传对应 PDF）。
2.「诊断」→ 查看评分与问题清单。
3.「选岗位方向」→ 让 AI 按简历推荐方向/岗位（或粘贴 `examples/sample_jd.txt`）→ 查看匹配度与缺失关键词。
4.「模拟面试」→ 逐题回答或跳过 → 全部处理完后生成评估报告。
5.「优化简历」→ 导出 `.txt` / `.docx` / `.pdf`。

样例覆盖技术岗、运营岗、有硬伤 vs 优秀简历对比、师范转产品四个场景。

### 连通性自检

打开 <http://127.0.0.1:5000/health>。它会发一次很小的模型调用；缺 Key、余额不足、网络失败都会给出白话提示。

---

## 配置

配置以环境变量为主，API Key 与服务商覆盖项可以从本机 `config.json` 兜底。

| 变量 | 默认值 | 作用 |
|---|---|---|
| `SILICONFLOW_API_KEY` | 空 | OpenAI 兼容接口的 Key；未设置时读本机配置文件。 |
| `DEEPSEEK_API_KEY` | 空 | DeepSeek 官网 Key；服务商解析为 `deepseek` 时使用。 |
| `ZHITU_PROVIDER` | 自动推断 | `siliconflow` / `deepseek` / `zhipu` / `moonshot` / `dashscope` / `custom`。未设置时，只有 `DEEPSEEK_API_KEY` 的机器走 DeepSeek，否则走硅基流动。 |
| `SILICONFLOW_BASE_URL` | 服务商默认 | 覆盖接口地址；也可指向自建 OpenAI 兼容端点。 |
| `SILICONFLOW_MODEL` | 服务商默认 | 模型名。硅基流动默认 `deepseek-ai/DeepSeek-V3`，DeepSeek 官网默认 `deepseek-flash`。 |
| `SESSION_TTL_SECONDS` | `1800` | 内存会话过期时间。 |
| `LLM_TIMEOUT_SECONDS` | `45` | 单次模型调用超时（共 3 次尝试）。 |
| `LLM_MAX_RETRIES` | `3` | 瞬时失败的尝试次数（4xx 不重试）。 |
| `ZT_DATA_DIR` | 未设置 | 把本机数据目录整体改到别处；测试 / 演示用。 |
| `ZT_HEADLESS` | 关闭 | 不弹框、不自动开浏览器；自动化测试用。 |

**服务商解析顺序**：显式环境变量 → 本机 `config.json`（`api_key` / `provider` / `base_url` / `model`）→ 服务商默认值。网页保存 Key 时会把 `api_key`、`provider` 和对应服务商的 `base_url` / `model` 一起写进 `config.json`（选「其它平台」时就是你填的那一对）；要固定服务商，也可设置 `ZHITU_PROVIDER` 或手工改 `config.json`。

**注意**：`SILICONFLOW_BASE_URL` / `SILICONFLOW_MODEL` 是历史变量名，优先级最高且对**所有**服务商生效（显式环境变量 > 本机配置 > 服务商默认值）；只想给某一家配地址/模型时，请用首页「换平台」或在 `config.json` 里写 `base_url` / `model`。

**模型选择**：不要用带长思考链的推理模型。实测同类型调用耗时波动很大（约 11–27 秒都出现过），演示要留余量；推荐非推理的 DeepSeek-V3 / `deepseek-flash`。

---

## 跑测试

单元测试在 `tests/unit/`，使用 Python 内置 `unittest`，所有模型调用都 mock，不需要 API Key。

**当前基线：116 个文件 / 1094 条用例。**

```bash
# 全量（Windows：python -m unittest discover -s tests\unit -t .）
python -m unittest discover -s tests/unit -t .

# 也可以只跑一个文件
python tests/unit/test_concurrency.py
python tests/unit/test_interview_flow.py
```

覆盖重点：

- **`test_concurrency.py`**：用 `threading.Barrier` 撞会话锁 / 任务锁 / 缓存锁，验证快照读取与丢失更新防护。
- **`test_interview_flow.py` / `test_followup_rounds.py`**：逐题状态机、快速/深度上限、提前收尾、跳过路径、重复追问拦截。
- **`test_question_bank.py`**：骨架选择、黑名单、长度校验、兜底与 `{keywords}` 填充。
- **`test_report_actions.py`**：三条下一步的确定性推导与截断。
- **`test_cache_util.py` / `test_cache_effective.py`**：命中/未命中、会话隔离、条目上限、`drop_sid()`。
- **`test_history.py` / `test_trail.py` / `test_history_entry.py`**：字段白名单、条数上限、原子读写、独立清空。
- **`test_eval_alignment.py`**：模型打乱 `per_question` 顺序时，报告仍按题目 id 对齐。
- 其余覆盖 `trainer`、`viz`、`schema`、`export`、输入管线等。

`tests/e2e_*.py`、`tests/real_e2e.py`、`tests/launch_smoke.py` 会启动真实服务并调用真实模型，需要有效 Key、会消耗 token，不属于提交前必跑项。

---

## 打包为单文件 exe

已附带 PyInstaller spec：

```bash
pip install pyinstaller
python -m PyInstaller --noconfirm 职途AI.spec
```

产物：`dist/职途AI.exe`，当前实测 **82,151,736 字节（约 78 MB）**（v3.1.0 候选构建；已发布的 v3.0.0 附件仍是 82,098,331 字节），构建于 2027-01-02，带图标，`templates/ static/ examples/ knowledge_base/` 已打进包内。打包产物不入库，建议放在源码目录之外。

- exe 以 `--windowed` 运行；启动失败时用 `console=True` 重打看日志。
- 首次打包约 3–8 分钟。
- 首次运行会自动打开浏览器，并在首页提供 API Key 设置框。

---

## 截图

<table>
  <tr>
    <td align="center">
      <img src="docs/screenshots/home.png" alt="首页" width="400"/><br/>
      <sub>首页：每日求职技巧 + 双入口</sub>
    </td>
    <td align="center">
      <img src="docs/screenshots/diagnosis.png" alt="简历诊断" width="400"/><br/>
      <sub>简历诊断：评分 + 问题清单</sub>
    </td>
  </tr>
  <tr>
    <td align="center">
      <img src="docs/screenshots/jd_match.png" alt="岗位匹配" width="400"/><br/>
      <sub>岗位匹配：匹配度 + 缺失关键词</sub>
    </td>
    <td align="center">
      <img src="docs/screenshots/interview.png" alt="模拟面试" width="400"/><br/>
      <sub>模拟面试：自适应多轮追问</sub>
    </td>
  </tr>
  <tr>
    <td align="center">
      <img src="docs/screenshots/report.png" alt="评估报告" width="400"/><br/>
      <sub>评估报告：三条下一步 + 逐题点评</sub>
    </td>
    <td align="center">
      <img src="docs/screenshots/optimized.png" alt="优化简历" width="400"/><br/>
      <sub>优化简历：可导出 Word / PDF</sub>
    </td>
  </tr>
  <tr>
    <td align="center">
      <img src="docs/screenshots/training.png" alt="训练场" width="400"/><br/>
      <sub>训练场：一次只练一道，不需要简历和 JD</sub>
    </td>
    <td align="center">
      <sub>第二个入口。单题练到 5 轮追问，看示范回答对照，<br/>再决定重来还是换一题。</sub>
    </td>
  </tr>
</table>

<p align="center"><img src="docs/screenshots/followup.gif" alt="自适应追问与收尾理由" width="640"/><br/><sub>自适应追问：每条追问带「为什么问这个」，本题收尾时说清理由（GIF，约 8 秒）</sub></p>

---

## 演示顺序建议

答辩 / 录屏可以按“追问 → 数据边界 → 闭环”讲，而不是从功能清单开始：

1. **先讲追问五层**：现场答一题，让 AI 追问；指出“回答够具体就提前收尾”“最多 5 轮”“随时可停”。这一步最能体现它不是固定问卷。
2. **再讲数据边界**：上传的 PDF 在内存里解析；落盘只有四类白名单文件；用户数据的唯一出站是用户自己的模型。开发者端额外抓公开求职资讯，但不携带任何用户数据、且只在 `--dev` 下发生。强调“本地优先但非离线”，不回避模型调用。
3. **最后讲闭环**：报告首屏的三条动作 → 逐题深度训练 → 优化导出 → 面试复盘 / 分数轨迹。用 `examples/` 里有硬伤 vs 优秀的简历做对比，诊断价值更直观。

训练场可以作为“老手入口”补一段：不需要简历和 JD，一题一循环。

---

## 目录结构

```
app.py                # Flask 入口、依赖注入装配、内存会话、context_processor、端口自检
web/                  # 9 个文件：home / resume / flow / interview / report / trainer / system / common
routes_analyze.py     # 异步思考流：POST /api/analyze + GET 轮询 + 后台 handler
services/             # 24 个文件：领域逻辑与 LLM 编排（interview / question_bank / cache / intel …）
services/intel.py     # 仅开发者端：抓公开求职/职场来源（Google News 中文查询 / 牛客 / GitHub）→ 规则筛选 → 一次模型摘要（含每日速览）
store/                # 4 个模块：路径 / 原子 JSON / 面试复盘 / 分数轨迹
templates/            # 18 个 Jinja2 页面
static/               # 本地 CSS / JS（无 CDN、无前端构建）
config.py             # 服务商解析、版本号、TTL、资源路径
llm.py                # OpenAI 兼容客户端：超时 / 重试 / 错误归一化
thinking.py           # 异步任务状态机 + 看门狗
resume_parser.py      # PDF / DOCX / TXT → 文本 → 清洗（内存解析）
kb.py                 # 知识库注入提示词
tests/unit/           # 116 个测试文件 / 1094 条用例（不调真实模型、不访问真实外网）
examples/             # 五套简历 + JD 样例 + test_upload.pdf
knowledge_base/       # 三份 JSON 语料（打包进 exe）
docs/                 # ARCHITECTURE.md / HANDOFF.md / RELEASE.md / screenshots/
```

逐文件职责与行数见 [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md)。

---

## 隐私与合规

- **本地优先，但不是在离线跑。** 用户数据只存在于进程内存；上传文件直接从内存解析，不写临时副本。磁盘上只允许出现四类东西：① 你填的 API Key（`%USERPROFILE%\.zhitu_ai\config.json`）；② 你主动在 `/kb` 改过的 `knowledge_base/*.json`；③ **你显式勾选“保存到本机”** 的面试复盘（`%USERPROFILE%\.zhitu_ai\history.json`，默认不写，最多 20 条，只存题目 / 作答 / 评分点评与截断后的岗位标识（JD 前 80 字），**不含简历正文**，可逐条或全部删除）；④ **分数轨迹**（`%USERPROFILE%\.zhitu_ai\trail.json`，诊断/面试成功后自动追加，只存分数 / 时间 / 类型 / 可选岗位名（诊断时为空），**不含简历正文、题目或作答**，最多 500 点，可单独清空）。
- **用户数据的唯一出站是你配置的模型。** 简历、JD、面试作答的正文会以明文发送给你配置的 OpenAI 兼容接口（默认硅基流动或 DeepSeek 官网），用于语义分析，**未做脱敏**。如果这不可接受，可以把 `SILICONFLOW_BASE_URL` 指向自建端点，把数据留在自己的网络里。
- **开发者端会额外抓取公开行业信息（仅 `--dev` / `ZT_DEV=1`）。** 启动开发模式时，本机控制台会拉取公开的求职/职场来源（Google News 中文主题查询、牛客搜索、GitHub 搜索，**都不需要登录**），在工单底部显示一组「行业动态（参考）」，并生成每日速览和最近 7 天周报。请求只带 `ZhituAI-Dev/1.0` 的 User-Agent，**不携带简历、JD、作答正文或任何本机数据**；当天结果缓存在 `%USERPROFILE%\.zhitu_ai\intel_cache.json`，同时按天追加到 `%USERPROFILE%\.zhitu_ai\opc_reports\intel_history.jsonl`，周报写到 `opc_reports\intel_week_YYYYMMDD.md`。不带开发开关时该模块根本不会被加载，不会发起任何请求，`/__dev/intel` 也不存在。
- **无账号、无遥测、无第三方脚本。** 当前浏览器会话只靠一个随机内存 `sid` 关联；没有跨会话身份，也没有分析或错误上报。页面与静态资源全部本地，没有 CDN。
- **只监听环回地址。** 服务绑定 `127.0.0.1`，没有鉴权；不要用公网反向代理暴露它——内存会话模型的前提就是“一台可信的本机”。
- 页面全程展示「AI 生成内容仅供参考，请人工复核」。

---

## 常见问题

**装了依赖仍报 `ModuleNotFoundError: No module named 'flask'`。**
多半是 Python 装在盘根（如 `D:\python.exe`）：`sys.prefix` 会算成 `D:`，site-packages 变成按盘符解析的相对路径。项目根目录的 `sitecustomize.py` 会自动补回绝对路径；根治办法是把 Python 装进普通目录（如 `D:\Python314`）或用虚拟环境。

**5000 端口被占用 / 关掉浏览器页面还活着。**
程序会在 5000–5019 内自动挑端口，页脚显示实际端口。双击版关浏览器不会退出进程，需在任务管理器结束「职途AI」再重启。

**导出的 PDF 里中文变方块。**
`reportlab` 需要中文字体（Windows 用宋体/雅黑，Linux 用 Droid/Noto，macOS 用苹方）；缺字体时退回 Helvetica，中文渲染不出来。
现在程序启动时会自检，缺字体时在导出页的「下载 PDF」旁边直接提示改用 Word（.docx 不需要字体），不用等拿到方块才发现。

**某一步突然很慢。**
模型延迟波动大，同类型调用实测 11–27 秒都出现过。页面用分阶段进度显示，不假装固定耗时；现场演示建议先跑一次预热并留出缓冲。

---

## 技术边界（明确不做）

不做账号系统、多租户、语音输入输出、自动投递岗位、招聘网站爬取；不做云端存储（简历 / JD / 作答正文仍会发给用户配置的模型）；前端不引 JavaScript 框架，服务端渲染优先。

---

## Roadmap

- [x] v2.0：五步主流程、本地优先合规表述
- [x] v3.0：异步“打字机”进度、自适应多轮追问、报告看板、Word/PDF 导出
- [x] 训练场 `/train`、题库出题管线、报告三条规则动作、会话级缓存
- [x] 本机面试复盘与分数轨迹（可分别清空）
- [x] `web/` + `services/` + `store/` 分层与依赖注入
- [x] 前端流式接线的收尾修复（2027-01-01：报告页「看示范 / 深度训练」改成 SSE 真逐字；面试答题保持同步页，原因见 HANDOFF 51）
- [x] 面试追问演示 GIF（2027-01-01：docs/screenshots/followup.gif，3 帧：提问 → 追问+为什么 → 上一题收尾理由）
- [x] 首次运行“三步拿到 Key”引导（2027-01-01：首页三步 + 不用 Key 的 `/example` 示例体验）
- [x] 启动时中文字体自检，导出页给白话提示（2027-01-01：缺字体时下载按钮上方提示改用 Word）
- [x] 移动端面试练习视图（2027-01-01：390/360 宽度下可答完一轮；浏览器打开即可，不是原生 App）
- [x] 更多可切换的模型服务商（2027-01-01：智谱 GLM / Kimi / 通义千问 变成内置可选；仍保留自定义平台）

---

## 参与开发

1. Fork 并新建功能分支。
2. 改动尽量小，风格与现有代码一致。
3. 补/改单元测试，保证全量通过。
4. 提交前跑 `python -m unittest discover -s tests/unit -t .`。
5. 发 PR 时写清改了什么、为什么。

发布清单见 [`docs/RELEASE.md`](docs/RELEASE.md)，当前内部状态与已知陷阱见 [`docs/HANDOFF.md`](docs/HANDOFF.md)。

---

## License

[MIT](LICENSE) © ZhiTu AI contributors
