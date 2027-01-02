# 职途 AI 架构说明

> 30 秒版：这是一个**单进程、单用户、服务端渲染**的 Flask 应用。`templates/` 出页面，`web/` 只做“接请求 → 调服务 → 回去渲染”，所有业务状态迁移在 `services/`，本机落盘只在 `store/`。用户数据的唯一出站是 `llm.py` 里用户自己配置的模型接口；此外仅在开发者端（`--dev` / `ZT_DEV=1`）由 `services/intel.py` 抓取公开求职/职场来源（Google News 中文查询 / 牛客 / GitHub，免登录），不携带任何用户数据。会话在内存里，访问地址固定为 `127.0.0.1`。

## 一、分层图

```mermaid
graph TD
  B["浏览器<br/>本地页面 + 原生表单"] --> T

  subgraph PAGE["页面层 · templates/（36 个 Jinja2 模板）"]
    T["服务端渲染 HTML<br/>无前端框架、无打包步骤"]
  end

  subgraph CTRL["控制器层 · web/（11 个文件）+ routes_analyze.py"]
    W["解析请求 → 调服务 → 渲染 / 重定向<br/>不定义状态迁移"]
  end

  subgraph DOMAIN["领域层 · services/（40 个文件）"]
    S["面试状态机、出题、评估、缓存、报告动作<br/>不 import Flask，可脱离请求单测"]
  end

  subgraph DATA["数据层 · store/（6 个模块）"]
    ST["本机 JSON 原子读写<br/>history.json / trail.json"]
    MEM["进程内会话 _SESSIONS<br/>30 分钟 TTL"]
  end

  subgraph EXT["外部与基础设施"]
    L["llm.py<br/>用户数据唯一出站：用户配置的模型"]
    I["services/intel.py<br/>仅开发者端：公开求职/职场来源（免登录）"]
    F["本机文件<br/>%USERPROFILE%/.zhitu_ai/"]
    KB["knowledge_base/*.json<br/>题库 / 关键词 / 硬伤"]
    RP["resume_parser.py<br/>PDF / DOCX 内存解析"]
  end

  A["app.py<br/>组装 app、_APP_DEPS、内存会话、端口自检"]
  C["config.py / thinking.py / kb.py"]

  T -->|HTTP| W
  W --> S
  W --> MEM
  W --> ST
  S --> L
  W -. 仅 DEV_MODE .-> I
  S --> KB
  S --> RP
  ST --> F
  A -. 注册路由、注入依赖 .-> W
  A --- MEM
  C -. 配置与任务状态 .-> W
  C -. 配置与知识库 .-> S
```

读图顺序：一次请求从浏览器到 `templates/` 再回到浏览器是外层循环；中间真正写业务的是 `web/ → services/ → store/`。`app.py` 不实现页面，只负责把各部分装到一起。

## 二、分层规则（为什么这么切）

1. **路由只做三件事：解析请求、调用服务、渲染或重定向。**
   以 `/interview/answer` 为例，路由只读取 `answer` / `skip` 两个表单字段、校验会话里有没有题目，然后调用 `services.interview_flow.submit_answer()`。追问上限、收尾、推进到下一题全部不在路由里。结果是同一套迁移规则可以被 `/interview/answer`、`/interview/followup_answer`、训练场和测试共同使用，不会出现“改了一处、漏了另一处”。

2. **业务状态一律下沉到 `services/`，可脱离 Flask 单测。**
   `services/interview_flow.py`、`services/trainer.py`、`services/report_actions.py` 只操作传入的普通 dict，不读写 `flask.session`，也不自己发网络请求。因此 `tests/unit/test_interview_flow.py`、`test_followup_rounds.py`、`test_trainer.py`、`test_report_actions.py` 可以直接构造输入断言输出，不需要 `test_client()`。

3. **共享对象经 `_APP_DEPS` 注入，禁止 `from app import ...`。**
   `app.py` 把 `_SESSIONS`、`_SESSIONS_LOCK`、`_get_session` 等对象放进 `_APP_DEPS`，各路由模块通过 `register(app, deps)` 接收，`web/common.unpack_deps()` 在装配时一次性校验缺失项。原因不是风格问题：`python app.py` 时入口模块名是 `__main__`，路由里再 `import app` 会让 `app.py` 以 `app` 模块名**再执行一遍**，产生两份 `_SESSIONS`。路由写入一份、`context_processor` 读取另一份，顶部步骤条就会永远读不到已完成状态。注入保证前台请求线程和后台分析线程操作的是同一份会话。

4. **数据落盘只走 `store/`，业务层不直接拼文件路径。**
   路径、原子写、损坏文件兜底、条数上限都集中在 `store/paths.py`、`store/jsonfile.py`、`store/history.py`、`store/trail.py`。测试用 `ZT_DATA_DIR` 把整个数据目录指到临时目录，不会碰用户真实记录。

5. **用户数据出站集中在 `llm.py`；开发者端抓取单独隔离。**
   `services/` 通过 `llm.chat()` / `chat_stream()` 调模型，不在别处直接建 HTTP 客户端。超时、重试、错误文案、JSON 兜底解析只在这一层维护；页面模板和静态资源全部本地，没有 CDN、遥测或第三方脚本。唯一的例外是 `services/intel.py`：它只在 `config.DEV_MODE` 为真时被 `web/opc.py` / `app.py` 调用，只拉公开求职/职场来源（免登录），不发送简历、JD 或本机数据，关闭开发模式时整段不加载。

## 三、一次完整请求：`POST /interview/answer`

对应文件：`templates/interview.html` → `web/interview.py / web/feedback.py` → `services/interview_flow.py` → `services/interview.py`。

1. **表单**：用户在当前题下方填写 `answer`，或点“这题先跳过”（`skip=1`）。表单 `POST /interview/answer`。
2. **路由**：`web/interview.py / web/feedback.py` 的 `interview_answer()` 取出会话 `data` 和 `data["interview_state"]`；没有题目就提示并重定向；空回答且非跳过就退回；否则调用 `submit_answer(data, state, text, skip)`。
3. **状态机**：`services/interview_flow.submit_answer()` 找到当前题对应的 exchange，调用 `ensure_exchange()` 补齐旧会话字段，把本次回答追加为一条 `user` turn。
4. **追问判定**：`maybe_followup()` 先读 `data["followup_mode"]`，用 `limit_for()` 得到上限（`fast=1`、`deep=5`）。已经到上限就直接收尾；否则调用 `interview.decide_followup(question, turns, asked, remaining)`。注意这里通过模块属性调用，测试里的 `mock.patch("services.interview.decide_followup")` 才能生效。
5. **模型判定**：`services/interview.decide_followup()` 发一次 JSON 模式的小请求（`max_tokens=400`、`temperature=0.4`），只回答“还要不要追问、追问什么”。模型说不需要、题干为空、和已问过的追问重复，或调用抛异常，都按“不再追问”处理——追问是增强项，不能卡住答题流程。
6. **写回状态**：需要追问时，把追问文本追加到 exchange，`rounds + 1`、`pending = True`，题目停在原处；不需要时调用 `finish_exchange()` 并 `advance()` 到下一题。跳过分支不调模型，直接收尾并推进。
7. **落会话**：路由把同一个 `state` 写回 `data["interview_state"]`。这里没有数据库，也没有后台线程参与，写入就是一次 dict 赋值。
8. **重定向**：`redirect(url_for("interview_play"))`。随后的 `GET /interview/play` 只读会话并渲染：有 `pending` 就显示追问问答框，否则显示“本题完成 / 下一题”。整个过程对用户是一次提交，对代码是一次“状态机调用 + 页面重绘”。

## 四、模块职责表

行数为**非空行**（与本次重构交接口径一致）。所有路径相对仓库根目录。

### 4.1 入口与基础设施

> 各表「行数」为文件**总行数**（`wc -l`），由 `tools/checkers/docs_stale.py` 校对；合并行按各文件相加。

| 文件 | 行数 | 职责 |
|---|---:|---|
| `app.py` | 819 | Flask 实例、`_APP_DEPS` 装配、内存会话与锁、模板全局变量、端口自检；不写路由业务 |
| `config.py` | 556 | 版本号、服务商解析（硅基流动 / DeepSeek 官网 / 智谱 / Kimi / 通义 / 自定义）、超时与 TTL、`resource_path()`、本机 Key 读写 |
| `llm.py` | 425 | OpenAI 兼容客户端；超时 / 重试 / 错误归一化 / JSON 兜底；同步与流式调用；用户数据唯一出站层 |
| `thinking.py` | 422 | 异步任务状态机、阶段推进、会话级代数/输入版本（`gen` / `epoch`）、看门狗（`MAX_TASK_SECONDS` 按 LLM 预算推导，当前 600s）、过期清理 |
| `resume_parser.py` | 174 | PDF / DOCX / TXT 字节 → 文本 → 清洗；体积与长度上限；不写临时文件 |
| `kb.py` | 141 | 本地知识库读取与提示词片段（简历硬伤 / JD 关键词 / 面试题） |
| `routes_analyze.py` | 400 | `POST /api/analyze` 建后台任务（在途去重），`GET /api/analyze/<task_id>` 轮询；`_run_*` 只推进阶段/返回 URL，真正干活的是 `services/flow_actions.py` |

### 4.2 控制器层 `web/`

| 文件 | 行数 | 职责 |
|---|---:|---|
| `web/__init__.py` | 6 | 路由包边界；只声明“包内禁止反向导入 app” |
| `web/home.py` | 132 | `/`、`/health`、`/progress`：首页、连通性自检、五步进度回看 |
| `web/resume.py` | 367 | 上传 / 粘贴 / 内存解析、结构化抽取、问卷式生成、优化、TXT/DOCX/PDF 下载（抽取/优化/问卷生成调用 flow_actions） |
| `web/flow.py` | 243 | 诊断结果页、JD 输入与匹配、优化结果页（诊断/匹配调用 flow_actions） |
| `web/interview.py / web/feedback.py` | 522 | 出题、逐题作答路由、追问三态、评估提交、本机复盘、分数轨迹、流式答题接口 |
| `web/report.py` | 245 | 报告页逐题深度训练、按需范文、Word/PDF 导出（含 SSE 接口） |
| `web/trainer.py` | 235 | 训练场：选题、单题作答、跳过、看示范、再来一遍 / 换一题 |
| `web/system.py` | 549 | 会话重置、网页设置 / 重置 API Key、知识库可视化 CRUD |
| `web/common.py` | 72 | 依赖解包、SSE 帧、附件响应；岗位名/轨迹写入已挪到 `services/trail_util.py`（保留 re-export） |

### 4.3 领域层 `services/`

| 文件 | 行数 | 职责 |
|---|---:|---|
| `services/__init__.py` | 1 | 包标记 |
| `services/interview.py` | 599 | 出题、评估、追问判定、深度训练回复、按需范文；面试相关 LLM 编排 |
| `services/interview_flow.py` | 215 | 面试逐题状态机：首答 / 追问 / 跳过 / 推进 / 模式上限 |
| `services/question_bank.py` | 507 | 题库加载、骨架选择、模型个性化改写、长度/黑名单校验、重试与骨架兜底、`{keywords}` 填充 |
| `services/viz.py` | 828 | 纯函数生成内联 SVG：分数条、简历健康卡、追问时间线；不调模型 |
| `services/report_actions.py` | 266 | 从报告规则推导恰好 3 条“下一步”：最低分题、共性短板、提升方向 |
| `services/trainer.py` | 229 | 训练场单题状态机，状态只写 `data["trainer"]` |
| `services/diagnosis.py` | 83 | 简历诊断：评分 + 问题清单 |
| `services/matching.py` | 59 | 简历 × JD 匹配：匹配度、缺失关键词、改进方向 |
| `services/job_reco.py` | 164 | 步骤 3：模型按简历推荐方向/岗位；选中岗位后写「典型要求」（非实时；禁止公司/薪资/时间断言）；平台搜索链接（只带岗位名） |
| `services/optimize.py` | 35 | 一键改写关键段落（不缓存） |
| `services/build_resume.py` | 49 | 问卷式问答 → 规范文本简历 |
| `services/extract.py` | 114 | 简历纯文本 → 结构化 JSON |
| `services/export.py` | 324 | 优化稿 / 评估报告 → DOCX / PDF；只读会话，不调模型；中文字体探测 `cjk_font_status()`（缺字体时导出页提示改用 Word） |
| `services/flow_actions.py` | 311 | 同步路由与异步任务共用的动作实现：extract / diagnose / match / questions / evaluate / optimize / build / 简历编辑；校验、缓存、会话写回、失效、轨迹都在这（2027-01-01 合并） |
| `services/trail_util.py` | 54 | 岗位名提取（`job_title_from_jd`）与轨迹安全写入（`safe_append_trail`）；web/common 保留同名 re-export |
| `services/cache_util.py` | 117 | 会话级 LLM 缓存：判定型 action、sha256 键、单会话 32 条、`drop_sid()` |
| `services/session_keys.py` | 89 | 换简历 / 换 JD 时的下游失效依赖表；真正清掉键时才清缓存 |
| `services/schema.py` | 78 | 模型输出的类型收敛工具，所有函数都不抛异常 |
| `services/kb_admin.py` | 833 | `knowledge_base/*.json` 的 CRUD、排序、字段校验与就地写回 |
| `services/intel.py` | 1199 | 仅开发者端：公开求职/职场来源（RSS/Atom + 牛客 + GitHub，免登录）抓取、规则打分去重、一次模型摘要（含每日速览与主题）、当天缓存与规则降级；DEV_MODE 关闭时不联网/不写盘 |
| `services/iteration_log.py` | 205 | 自迭代记录：每次生成工单追加一行到 `opc_reports/iteration_history.jsonl`，「最近 7 天」按天对比待办数/消失/新增/情报；演示模式不记 |
| `services/intel_history.py` | 374 | 情报长期留存（按天追加 `intel_history.jsonl`）与 7 天周报（确定性统计 + 写 `intel_week_YYYYMMDD.md`）；演示模式不记 |
| `services/intel_suggest.py` | 193 | 行业动态 → 产品建议：模型读当天情报 + 工单现状给 2~3 条建议；单独一栏、待确认，写进反馈池并重跑后才进要动手的事 |
| `services/autorun.py` | 129 | 每天自动跑：用 `schtasks` 注册登录时 + 08:00 两条任务计划，状态读 `autorun.json` |

> 根目录的 `kb.py` 是“读取知识库并拼提示词”的运行时工具，不属于 `services/`；`services/kb_admin.py` 只负责 `/kb` 页面的编辑写回。

### 4.4 数据层 `store/`

| 文件 | 行数 | 职责 |
|---|---:|---|
| `store/__init__.py` | 7 | 数据层边界：路径、原子写、复盘、轨迹四件事 |
| `store/paths.py` | 75 | `%USERPROFILE%/.zhitu_ai/` 路径；`ZT_DATA_DIR` 覆盖 |
| `store/jsonfile.py` | 100 | 容错读 + `.tmp` → `os.replace` 原子写 |
| `store/history.py` | 114 | 面试复盘：默认不写、最多 20 条、字段白名单 |
| `store/trail.py` | 179 | 分数轨迹：最多 500 点、按天聚合、独立清空 |
| `store/feedback.py` | 310 | 反馈池：bug 与建议分开存、每条一个 JSON、五态状态机、指纹去重计数 |
| `services/feedback_rules.py` | 66 | 反馈准入：长度校验 + 隐私扫描（命中整条拒绝，不静默清洗） |
| `services/feedback_analyze.py` | 274 | 「分析反馈」：模型判严重度 + 出建议可行性报告（手动触发，不进流水线） |
| `tools/checkers/user_reports.py` | 130 | 只把「已判阻塞且未结案」的反馈带进工单；未分析的一律不进 |

### 4.5 页面层 `templates/` 与静态资源

| 文件 | 行数 | 职责 |
|---|---:|---|
| `templates/base.html` | 671 | 页面骨架、步骤条、合规横幅、全局“打字机”轮询脚本；v3.1 起接入 tokens/motion/ux（`head_extra` 给页面级样式） |
| `templates/index.html` | 312 | 首页：求职头条轮播、双入口、无 Key 引导；v3.1 加五步条与入场标记 |
| `templates/upload.html` | 68 | 上传 / 粘贴简历 |
| `templates/resume_view.html` | 115 | 结构化简历查看与手工修正 |
| `templates/build.html` | 41 | 问卷式简历生成表单 |
| `templates/build_result.html` | 24 | 问卷生成的简历结果 |
| `templates/jd.html` | 105 | 选岗位方向：AI 推荐方向/岗位 + 典型要求草稿；也保留上传/粘贴 JD |
| `templates/diagnosis.html` | 95 | 诊断结果 |
| `templates/match_result.html` | 74 | 岗位匹配结果 |
| `templates/interview.html` | 172 | 逐题面试：回答、追问、跳过、模式切换 |
| `templates/report.html` | 342 | 评估报告：三动作、逐题点评、深度训练、保存到本机 |
| `templates/optimized.html` | 33 | 优化后的简历 |
| `templates/train.html` | 245 | 训练场单题页 |
| `templates/history.html` | 162 | 面试复盘 + 分数轨迹 + 删除入口 |
| `templates/progress.html` | 76 | 五步进度时间线 |
| `templates/kb_admin.html` | 390 | 知识库可视化编辑 |
| `templates/health.html` | 10 | 模型连通性自检 |
| `templates/error.html` | 10 | 404 / 500 错误页 |
| `static/css/style.css` | 2123 | 深空主题、响应式布局、`prefers-reduced-motion` 降级 |
| `static/js/scene.js` | 209 | 首页背景互动层；无第三方依赖 |
| `static/css/tokens.css` | 342 | v3.1 设计 token：间距/圆角/表面/文字层级/三档动效时长；减少动态效果时归零 |
| `static/css/motion.css` | 259 | v3.1 动效与交互层：网格降噪、按压、入场（`.js-motion`）、View Transitions、Toast、reduced-motion 降级 |
| `static/css/home.css` | 183 | 首页专用：五步条、能力卡抬升、hero 精修（从 index.html 内联 style 搬出） |
| `static/js/ux.js` | 178 | v3.1 交互增强：入场/按压/数字滚动/轻提示，全部有 no-JS 降级；零外部请求 |

### 4.6 开发者端：两条流水线（别混）

启动时加 `--dev` 或 `ZT_DEV=1` 才会注册 `/__dev`，关闭时连模块都不 import（404）。里面有两条**不同**的流水线：

**① 产品链路 `/__dev/flow`** —— 用户实际走的七步：
上传 → 解析 → 诊断 → 岗位匹配 → 出题 → 面试评估 → 简历优化。
数据来自运行账本（`runlog.jsonl`）里按动作聚合的今日调用次数与耗时；不调模型、不读网络。

**② 迭代流水线 `/__dev/pipeline`** —— 开发者每天跑的一圈，**有分叉**：

```
        ① 采集 ──→ ② 筛选 ──┐
                              ├──→ ④ 工单
        ③ 自查 ───────────────┘
```

- ② 与 ③ **并行**，互不依赖；④ 必须等两边都结束
- 状态机在 `services/pipeline_run.py`：后台线程 + `ThreadPoolExecutor(2)`，
  每个节点有 `idle / running / done / failed` 四态，前端每 700ms 轮询 `/__dev/pipeline/status` 就地改 SVG
- ① 抓取（`services/intel.py`，公开求职/职场来源（免登录），仅开发者端）、② 规则打分 + 一次模型摘要（含每日速览/主题）、
  ③ 四个检查器（+ 可选完整自检）、④ 合成 Markdown 落 `opc_reports/`
- 情报**只作参考**进工单，不进入行动表

> 画图时最容易犯的错：把 ①→②→③→④ 画成一条线。测试会断言"指向工单的边来自筛选与自查两条"，
> 改回直线就会红。

## 五、数据落盘位置

默认目录：`%USERPROFILE%\.zhitu_ai\`（Windows）或 `~/.zhitu_ai/`（macOS / Linux）。自动化测试可用 `ZT_DATA_DIR` 整体改到临时目录。

| 文件 | 什么时候写 | 内容 | 明确不含 |
|---|---|---|---|
| `config.json` | 用户在网页保存 API Key 时；也可手工写 `provider` / `base_url` / `model` | API Key 与服务商覆盖项 | 简历、JD、面试作答 |
| `history.json` | **仅当**用户在报告页勾选“保存到本机” | 最多 20 条：`id`、时间、目标岗位标识（JD 截断 80 字）、题目、作答、报告中的分数 / 评语 / 表达评价 | **简历正文**；未勾选时不写 |
| `trail.json` | 诊断或面试评估成功后自动追加 | 最多 500 个点：`id`、时间、`kind`（`diagnosis` / `interview`）、0–100 分、可选岗位名（面试时取 JD 标题；诊断时为空，≤40 字） | **简历正文**、题目、作答、点评 |

另外两处不是“用户数据”：

- `knowledge_base/*.json`：只有用户主动在 `/kb` 编辑知识库时才会被改写；里面是公开的题库 / 关键词 / 硬伤语料，不是个人简历。
- 上传文件：在内存里直接解析，**不落临时文件、不在磁盘留副本**。简历正文只存在于进程内存的会话中，进程退出即消失；会话另有 30 分钟不活动回收。

删除入口：面试复盘页可单条删除或清空 `history.json`；同一页的“清空分数轨迹”只清 `trail.json`，两者互不影响；首页“重新开始”清空当前内存会话。

## 六、四条红线

1. **只监听 `127.0.0.1`。** `app.run(host="127.0.0.1", ...)` 写死在入口；端口被占时只在 5000–5019 内向上找，不对外绑定。这不是部署偏好，而是产品前提：应用没有账号体系、没有权限模型，会话靠浏览器 Cookie 里的随机 `sid` 关联内存 dict。一旦监听公网，任何拿到/猜到 sid 的人都能读到对应会话。
2. **无账号、无登录、无多租户。** 一份进程内存就是全部在线状态；`_SESSIONS` 用 `sid → dict`，30 分钟 TTL 惰性回收。它服务的是“一台电脑、一个用户、一个浏览器会话”。
3. **用户数据的唯一出站是用户配置的模型；开发者端只抓公开资讯。** 简历 / JD / 作答正文会以明文发给 `SILICONFLOW_BASE_URL` 指向的 OpenAI 兼容端点（默认硅基流动 / DeepSeek 官网 / 智谱 GLM / Kimi / 通义千问，可改成自建端点）。开启 `--dev` / `ZT_DEV=1` 时，`services/intel.py` 会额外抓取公开求职/职场来源（Google News 中文查询 / 牛客 / GitHub，免登录），请求只带 `ZhituAI-Dev/1.0` UA，不含任何简历、JD、作答或本机数据，结果缓存在 `%USERPROFILE%\.zhitu_ai\intel_cache.json`；普通模式不加载该模块、不发请求。除此之外没有遥测、账号上报、错误上报、CDN 或第三方脚本；页面和静态资源全部来自本地。
4. **本机记录走白名单。** 磁盘上只允许出现上面那张表里的内容。`store/history.py` 用 `_clean_record()` 重建字段，`store/trail.py` 用 `_clean_point()` 重建字段，调用方多传的字段不会落盘——尤其是简历正文。

> 试点 / 评测数据（如有）只在本机生成、本机导出，不随应用上传，也不进入上述任何自动写入路径。页面全程展示“AI 生成内容仅供参考，请人工复核”。

### 6.1 打包说明：exe 里为什么带 `tests/` 与 README

`职途AI.spec` 有意把 `tests/`、`README*.md` 打进单文件 exe（tests 约 2.7 MB / 82 MB）。开发者端有「完整自检（含单元测试）」要真的跑这些测试文件，`docs_stale` 检查也要读 README；用户版与开发者端共用同一个 exe。2027-01-02 评审后决定保持现状（方案 A）——若要瘦身，应改成 dev / 用户双构建，而不是直接移除。

## 七、接手时从哪读

1. 先读 `app.py` 里的 `_APP_DEPS` / `register(app, deps)`（`register` 在文件后半）：这是所有模块共享同一份状态的入口。行号会随改动漂移，按符号名定位。
2. 再按业务顺序读 `web/home.py` → `web/resume.py` → `web/flow.py` → `web/interview.py / web/feedback.py` → `web/report.py`；训练场独立，读 `web/trainer.py`。
3. 面试的“真正规则”在 `services/interview_flow.py`，模型判定在 `services/interview.py` 的 `decide_followup()`。
4. 落盘规则在 `store/paths.py` + `store/history.py` + `store/trail.py`，先看字段白名单再看读写。
5. 改任何状态迁移前，先跑一遍 `python -m unittest discover -s tests/unit -t .`（116 个文件 / 1094 条，全部离线）。
