# 交接文档 · 职途 AI（zhitu-ai）现状（2026-11-01）

> 用途：新会话 / 换人接手时**先读这一份**，再读 [`docs/ARCHITECTURE.md`](ARCHITECTURE.md)。以下结论都是在本机实测过的，不是推测。

## 一、这是什么

本地单用户的求职助手（Flask + 内存会话，跑在 `127.0.0.1:5000`，端口被占会自动往后找）：

上传简历 → AI 结构化解析 → 简历诊断（评分 + 逐条硬伤）→ 粘贴 JD → 岗位匹配（缺失关键词）
→ 模拟面试（6 题，**自适应多轮追问：快速 1 轮 / 深度最多 5 轮，回答够具体就提前收尾**）→ 评估报告
→ 一键优化 → 导出 Word/PDF。

另有一个不进主流程的入口：**训练场 `/train`**，不需要简历和 JD，一题一循环。

**不是离线应用**：简历、JD、面试作答的正文会明文发给你配置的模型（默认硅基流动，或 DeepSeek 官网）。

## 二、当前状态（2027-01-02）

| 项 | 值 |
|---|---|
| 代码 | `D:\我的项目\zhitu-ai`；工作区干净，最近提交见 `git log --oneline -10` |
| 版本 | `3.1.0`（**开发候选，未发布**；唯一来源 `config.APP_VERSION`，页脚展示）。已发布：`v3.0.0`（tag `b26953a`，GitHub Release https://github.com/SSChara007/zhitu-ai/releases/tag/v3.0.0 ，附件 `zhitu-ai-v3.0.0.exe` / `zhitu-ai-v3.0.0-windows.zip` / `THIRD_PARTY_LICENSES-v3.0.0.zip`） |
| 测试 | **116 个 unit 文件 / 1094 条用例全过**（约 3–4 分钟，全部 mock，不需要 API Key） |
| 模型 | 当前机器实测走 **DeepSeek 官网**（`deepseek-flash`，Key 在机器环境变量 `DEEPSEEK_API_KEY`）；内置可选：硅基流动 / DeepSeek 官网 / 智谱 GLM / Kimi / 通义千问（`config.PROVIDER_DEFAULTS`），任意 OpenAI 兼容端点走 custom |
| 应用 | `python app.py` 可启动；`/`、`/resume`、`/kb`、`/progress`、`/train` 均为 200 |
| 打包产物 | `D:\builds\zhitu-ai\dist\职途AI.exe`（**82,151,736 字节**，v3.1.0 候选构建，PyInstaller onefile；桌面那份被占用时先关掉再覆盖）与桌面 `职途AI-用户版-v3.1.0.zip`（**81,695,144 字节**，含 exe + 使用说明 + 示例文件 + `LICENSE` / `THIRD_PARTY_NOTICES.md` / `licenses/`）。v3.0.0 发布附件不变（exe 82,098,331 字节） |
| 仓库体量 | 产品代码 69 个 .py / 16410 行；模板 36 个；路由 105 条 |
| 代码分层 | `web/` 11 个文件；`services/` 40 个（含 `intel_history` / `autorun` / `iteration_log` / `intel_suggest` / `balance`）；`store/` 6 个；`tools/checkers/` 8 个（都含 `__init__.py`） |
| 每日工单 | `python tools\workplan.py` → `opc_reports\workplan_YYYYMMDD.md`（仓库驱动，零网络零模型）；开发者端可再点「交给 AI」生成 `agent_task_*.md` 任务书 |
| 依赖 | flask / pdfplumber / python-docx / reportlab / openai / pillow（见 `requirements.txt`） |

## 三、常用命令

```powershell
# 跑全量单元测试（必须有 OK 才提交）
cd D:\我的项目\zhitu-ai
python -m unittest discover -s tests\unit -t .

# 启动（源码方式）
python app.py

# 打包（产物直接放 D:\builds\zhitu-ai\dist\，不要留源码目录）
python -m PyInstaller --noconfirm 职途AI.spec

# 核对文档里的数字是否还成立
git ls-files | wc -l

# 每日工单：把仓库真实状态变成"带落点文件 + 验收方式"的待办
python tools\workplan.py            # 写 opc_reports\workplan_YYYYMMDD.md
python tools\workplan.py --print    # 只看不写
python tools\workplan.py --no-tests # 跳过跑测试

# 真实全流程验收（会花 token，约 14 次模型调用）
python tests\real_e2e.py                 # 6 题全跑
python tests\real_e2e.py --questions 2   # 只答 2 题，省 token
python tests\real_e2e.py --snapshots D:\tmp\shots   # 顺便存页面快照
python tools\shot.py D:\tmp\shots\png D:\tmp\shots\*.html   # 快照 → PNG 截图
```

`tests\` 下的 `e2e_*.py` / `real_e2e.py` / `launch_smoke.py` 要真 Key、会消耗 token，**不要**放进提交前的必跑项。

## 四、必须知道的坑（都踩过）

### 4.1 架构与会话（本次重构新增/强化的六条）

1. **`web/` 下禁止 `from app import ...`。**
   `python app.py` 时入口模块是 `__main__`；路由里 `import app` 会让 `app.py` 以 `app` 模块名再执行一遍，产生两份 `_SESSIONS`。表现是“步骤条永远不显示完成”“报告读不到刚才的作答”。共享对象一律从 `app.py` 的 `_APP_DEPS` 注入，`web/common.unpack_deps()` 在装配时校验缺失项。
2. **训练场用 `data["trainer"]`，报告页深度训练用 `data["train"]`——只差一个字母。**
   两者生命周期完全不同：清训练场不能把报告页的辅导对话一起清掉。`services/trainer.py` 和 `web/trainer.py` 只碰 `trainer`；`web/report.py`、`web/interview.py` 只碰 `train`。新增清理逻辑前先确认键名。
3. **评估报告按题目 `id` 对齐，不能按位置对齐。**
   提示词要求模型回传 `"id": "q1"`，但模型不保证 `per_question` 顺序。`services/interview.py` 先建 `id → 下标` 映射，带 id 的条目按 id 归位；同一 id 重复只留第一条；不在题目列表里的 id 丢弃；完全没带 id 的条目才退回按位置补。改评估解析时不要退回 `zip(questions, per_question)`。
4. **题库骨架里的 `{keywords}` 占位符必须填充，否则用户会看到字面量。**
   模型改写通常会自己填；一旦走骨架兜底分支，`fill_placeholders()` 必须用 JD 命中词或骨架 tags 替换。新增兜底路径时也要过这一层（`services/question_bank.py`）。
5. **`cache_util.drop_sid()` 以前全仓没人调用，会话过期后缓存会漏。**
   现在 `app._cleanup_expired()` 在清 `_SESSIONS` 时同步 `drop_sid(sid)`；`services/session_keys.invalidate()` 在真的清掉下游键时也会 `drop_sid(sid)`（没清掉任何键时不清，避免同输入重跑反而 miss）。不要删这两个调用。
6. **模型延迟波动很大，演示要留余量。**
   同类型调用实测 11–27 秒都出现过（DeepSeek 官网 / 硅基流动都会抖）。页面有分阶段进度，但不要给“固定 3 秒出结果”的承诺；现场演示先预热一次，并留出缓冲。

### 4.2 环境与打包

7. **Python 装在盘根 `D:\python.exe`**：`sys.prefix` 会算成 `D:`（缺反斜杠），site-packages 变成驱动器相对路径 `D:Lib\site-packages`。只要当前目录在 D 盘，`python app.py` 就报 `ModuleNotFoundError: No module named 'flask'`。
   已在项目根目录加 `sitecustomize.py` 自动补绝对路径（正常安装的 Python 上是空操作）。**根治办法**：把 Python 装进普通目录（`D:\Python314`）。
8. **`.gitignore` 里 `docs/*` 只放行 `HANDOFF.md`、`RELEASE.md` 和 `screenshots/`**：往 `docs/` 放新文档前必须先在忽略规则里加白名单，否则文件被静默忽略、commit 里根本不会出现。`docs/ARCHITECTURE.md` 已加白名单 `!docs/ARCHITECTURE.md`；新增文档照办。
9. **打包产物不要留在源码目录**：`dist/`、`build/`、`*.zip` 体积大。统一放 `D:\builds\zhitu-ai\`，源码目录只留代码和文档。
10. **PDF 中文靠系统字体**：reportlab 找不到宋体/雅黑（Linux 上 Droid/Noto）就退回 Helvetica，中文变方块。打包 exe 不解决这个，取决于目标机器字体。
11. **别用推理模型**：硅基流动的 V3.2 / R1、DeepSeek 官网的 `deepseek-v4-pro` 都带思考链，单步 40–100 秒，会直接冲垮交互。当前默认：硅基 `deepseek-ai/DeepSeek-V3`、官网 `deepseek-flash`（`config.PROVIDER_DEFAULTS`）。

### 4.3 交互与模型调用

12. **流式（SSE）：报告页已接、面试答题仍同步（2027-01-01 定稿）。** `llm.chat_stream()` + `/report/answer/<qid>/stream`、`/report/train/<qid>/stream` 由 `templates/report.html` 通过 `ZT.streamSSE` 接入（逐字显示；首块约 3–4s）。`/interview/answer_stream` 仍不接：它只是「同步判定完再整块吐」，无逐字收益、切状态还要整页重渲染。**历史教训（保留）**：若以后接需要跳转的流式接口，别依赖 `done` 事件做跳转——用「收到最后一块后 500ms 空闲定时器再跳」或由服务端最后一帧带跳转地址。2027-01-02 修了 `ZT.streamSSE`：出错后不再触发 `onDone`、非 2xx 保留服务端文案。
13. **不要用字符串替换改代码**：路由与模板里有大量同名片段，替换容易静默改错位置。按行定位、改完立刻跑测试。
14. **测试必须走 `-m unittest discover`**：以前 README 写的是 `for f in tests/unit/*.py` 逐个跑，在盘根 Python 环境里会集体失败、看起来像“测试全挂”。
15. **`subprocess(text=True)` 在中文 Windows 上按 GBK 解码**，而 git / unittest 输出是 UTF-8，直接抛 `UnicodeDecodeError`（后台线程崩、结果静默变空）。`tools/workplan.py` 里统一走 `_run()` 强制 `encoding="utf-8", errors="replace"`，新写的脚本别绕开它。
16. **旧的 OPC 流水线（抓 RSS 的 4 个 Agent 版）不在仓库里**：2026-10 开源清理时按 `.gitignore` 的“内部文件”规则排除，从未进过 git。原始代码只在 `zhitu-ai.zip` 备份里；新版仓库驱动工单是 `tools/workplan.py`，不要指望 `opc_pipeline.py`。
17. **换模型服务商要重调 `max_tokens`**：DeepSeek 官网 `deepseek-flash` 在 `max_tokens=700` 时对“诊断/匹配”这类长 JSON 提示词**直接返回空串**（不报错），表现为“AI 结果解析失败”或页面静默跳回上一步。已把 diagnosis/matching 提到 1800、面试出题 1600、**评估报告 2600**；`llm.chat()` 另有兜底：空响应或 JSON 结尾不完整时自动把预算翻倍（最多 4000）重试一次。
18. **评估报告曾经是最慢的一步（41 秒），已治**：原因是提示词要求 6 题各给 200 字范文，一次吐 2000+ token。现在范文改成「点开再生成」（`POST /report/answer/<qid>`，结果缓存在会话），报告降到约 10–15 秒，点开单题约 5 秒。改这条链路时注意：`EVAL_PROMPT` 里已经明确要求**不要**输出 `model_answer`，别又加回去。

### 4.4 开发者端

控制台共 **9 个页签**，用两道竖线分成三组：
`用户流程 · 用户反馈` ｜ `总览 · 流水线 · 每日工单 · 报告` ｜ `行业动态 · 知识库 · 预编辑知识库`。
「出题质量」页功能保留但不给入口（导航与总览卡片都已移除，直连 `/__dev/quality` 仍可用）；
「任务看板」已并入「用户流程」，`/__dev/tasks` 变成 302 重定向。


19. **两条流水线不是一回事，别混着说。**
    `/__dev/flow` 是**产品链路**（用户走的七步，数据来自运行账本）；
    `/__dev/pipeline` 是**迭代流水线**（采集 → 筛选 ∥ 自查 → 工单，会真跑）。
    迭代流水线**有分叉**：② 筛选与 ③ 自查并行，同时汇入 ④ 工单。测试会断言"指向工单的边来自这两条"，
    谁把它画回一条直线，测试就红。
20. **流水线状态只存在进程内存里。**
    `services/pipeline_run.py` 的 `_STATE` 在重启后清空，页面会回到"今天还没跑过"，但工单文件还在
    `opc_reports/` 里。要持久化得另做，别指望它跨重启记住"上次跑到哪"。
21. **「完整自检」在测试里跑会让测试套件递归跑自己。**
    它内部会 `python -m unittest discover`，而被测的正是这个套件——实测一次 301 秒。
    测试里必须设 `ZT_FAST_HEALTH=1` 跳过跑测试那一步；控制台按钮不受影响。
22. **`/__dev/pipeline` 的运行表单必须带 `data-stream="1"`。**
    否则全局表单拦截器会叠一个「AI 正在分析中…」的转圈，挡住按钮、还让人以为在等模型。
    这个属性是"跳过全局提交拦截"的既有开关。
23. **抓取源必须实测，不能凭"看起来是个 RSS 地址"就写进默认值。**
    The Muse 的 feed 现在返回 HTML 页面，而 **HTML 是良构 XML**，解析器照样能解析成功、得到 0 条，
    于是显示"抓取成功 0 条"——最坑的失败形态。现在 `parse_feed` 校验根元素必须是 `rss`/`feed`/`rdf`，
    不是就明确报"不是 RSS/Atom 内容"。换源时先用 `/__dev/intel` 的「先测一下」验一遍。
    **2026-12-31 第二轮需求**：旧的英文源全部下掉（Glassdoor 两个 feed 现在 308 后 403；
    ResumeWorded / ResumeGenius / CareerSidekick / Coursera 按「只留中文」移除；The Muse / Vault 更早以前
    就返回 HTML / 404）。现在的默认 8 个源全是免登录、中文为主：5 个 Google News 中文主题查询
    （校招政策 / 简历面试 / 行业岗位 / 薪资就业 / 公司招聘）+ 牛客搜索页 + 2 个 GitHub（Search API，
    「本周新热门」和「求职主题」；github.com 网页这几天多次连不上，api.github.com 可用）。
    非 RSS 来源靠源配置里的 `kind`（`nowcoder` / `github_new` / `github_search`）走各自的解析；
    `load_sources` / `save_sources` 会保留 `kind`。牛客的服务端渲染时有时无（实测约一半是 5KB 的空壳页），
    适配器最多重试 5 次；仍失败就如实显示失败。换源前仍先用 `/__dev/intel` 的「先测一下」验。
24. **`pipeline_graph` 的画布高度不是自由的。**
    底部有一行脚注在 y=666，画布砍到 660 就会把它切掉一半。改布局时先算清最靠下的元素坐标
    （`max(y)`），别只看节点。
25. **用 CDP 脚本操作浏览器时，`ws.onopen = fn` 有竞态。**
    如果 socket 在赋值之前就已 OPEN，`onopen` 永远不会触发，脚本静默挂死（我这周挂过两次）。
    一律 `if (ws.readyState !== 1) await new Promise(r => ws.addEventListener("open", r));`，
    并给脚本加超时看门狗。

26. **空数据时会自己编结论——这是这一周最集中的一类 bug。**
    满数据下页面基本都是对的，没数据时才出错。已经抓到的六个：
    - 总览"单测"卡片写"全部通过"，而那个函数只数 `def test_` 行数、一条都没执行；
    - 试点页 0 条事件却显示"1 个人在用"（本机被无条件算作一个来源）；
    - 出题质量页在没有任何出题记录时，给 12 道题全打上"从没用上 · 题库标签和你的岗位不搭"；
    - 同一个页面的"模型完全没响应 0"，分母也是 0，读起来像"零失败"；
    - 报告页列出仓库自带的历史工单（10 月的），评委以为今天跑过；
    - 流水线首开四节点全绿，而状态条写着"今天还没跑过"。

    **新页面/add 任何统计卡片之前，先问三个问题**：
    ① 分母是 0 时显示什么？（`—`，不是 `0`）
    ② 这个数字是"没有数据"还是"结果是坏"？（两者不能同一个呈现）
    ③ 页面上有没有另一处文字和它矛盾？（比如"还没跑过"和四个绿勾）

    写测试的方式：直接构造空数据调用，断言**不出现**那些结论词（"全部通过""从没用上""1 个人"），
    而不是只断言"页面能打开"。

27. **反馈池：提交不定性、分析才定性、只有阻塞进工单。**
    产品页页脚的「遇到问题？提一条 →」进 `/feedback`；控制台多一个「反馈收件箱」页签。
    链路是：提交（**不定严重度**）→ 手动按「分析反馈」（模型判严重度 + 出建议可行性报告）
    → 判为「阻塞」且未结案的才进每日工单。
    三个容易改错的点：
    - **未分析的反馈绝不能进工单**（工单是"今天最该改的三件事"，放原始反馈会稀释它）；
    - 分析失败要**保留上一次判定**，不能清空也不能退回规则兜底（那会让"没分析"看起来像"分析过了"）；
    - 报告用的是**分析后重新读出的记录**——用分析前的快照会漏掉刚判定的阻塞项（这个 bug 我第一版就有）。
    隐私口径沿用试点导入：命中简历/回答正文、手机号、邮箱，**整条拒绝**，不偷偷删改。

28. **演示脚本里的数字必须现算，不能写死。**
    `/__dev/demo` 是照着念的台词，它曾经写死过"48 个文件 / 585 条用例 / 53 次提交"，
    而当时实际是 60 / 663 / 83。现在测试规模与提交数由页面现算
    （`_demo_facts()`，读 `tests/unit` 与 `git rev-list`）；没有 git 时那句直接不念，不编数。
    `tests/unit/test_dev_console_facts.py` 会拦住写死的旧数字。

29. **「完整自检」的测试子进程不能继承开发者端开关。**
    子进程带着 `ZT_DEV`/`ZT_DEMO` 时，套件会在开发者端环境下再触发一次自检 → 递归 →
    300 秒超时 → 报出"0 条里失败 0 条"这种自相矛盾的结论。`tools/workplan.py` 的
    `_child_env()` 会摘掉这些变量并强制 `ZT_FAST_HEALTH=1`。实测从 300 秒降到 37 秒。
30. **测试会写脏仓库里的知识库种子——必须隔离写路径。**
    `tests/unit/test_kb_user_readonly.py::test_write_api_is_open` 原本直接 POST
    `/kb/api/pitfalls/add`，而源码模式下知识库写路径就是仓库里的
    `knowledge_base/seed_resume_pitfalls.json`——于是每跑一次测试就往种子里多塞一条
    「测试硬伤条目」，一路进了十几个提交（2026-12-31 清理时已有 34 条，初始 8 条里
    的「缺少量化成果」也被挤掉了）。现在测试把 `config.knowledge_base_write_path` /
    `knowledge_base_read_path` 指到临时副本再断言真的写进去了；种子文件已从
    `19635b4` 恢复回 8 条。**以后写「真的会落盘」的测试，先看 `config.*_path` 有没有被换掉。**
31. **用户首页不再有「过去 7 天」数字条，别再挂回去。**
    那条「过去 7 天，它自己给自己开的活」对用户是误导：`services/selfwork.py` 的
    反馈/已处理数是**全量**的（没有 created_at 窗口），自检次数才按文件 mtime 算 7 天，
    拼在一起看起来像"过去 7 天"其实是旧数据。用户要求删掉，模板与 `web/home.py` 的
    引用都已移除，测试断言两边都不得再出现 `selfwork`。模块本身还在，开发者端将来
    要做 7 天自迭代记录时可复用，但**用之前先把每个数的口径写对**。
32. **自迭代记录在 `opc_reports/iteration_history.jsonl`，每天生成工单时自动追加一行。**
    两个写入点：每日页「只重新自查」（`web/opc.py::_save_daily_report`）和流水线 ④ 工单
    （`services/pipeline_run.py::write_workplan`）。演示模式（`DEMO_MODE`）不记——
    样例数据混进 7 天趋势就不可信。读在开发者端「每日工单」页底部「最近 7 天（自迭代记录）」：
    同一天取最后一条；「消失」= 上一个有记录的日子里出现过、这次没有再出现（多半修掉了），
    「新增」反过来；窗口只取最近 7 天，窗口外的不拿来当基准。
    记录失败不会把已落盘的工单说成失败——异常信息里会写明「工单已保存为 X，但自迭代记录没写进去」。

33. **情报的每日速览 / 主题 / 长期留存 / 周报。**
    - `summarize()` 现在返回 `(summaries, brief, error)`：`brief` 就是页面/工单里的「今日方向（模型总结）」（≤200 字），
      每条摘要带 `theme`（`intel.THEMES` 五个之一；模型没标注就用 `theme_by_rules` 兜底）。
    - `intel.save_cache()` 写成功后，`services/intel_history.py` 往
      `opc_reports/intel_history.jsonl` 追加一行（同一天多条取最后一条）——「长期按天存」。
    - 周报是**确定性统计**（不调模型）：`intel_history.weekly()` 给 5 块——每天抓/选多少、
      反复出现的主题、和上一个 7 天比的新出现/消失主题、值得关注的条目、与最近 7 天工单的词面重合
      （`iteration_log.recent_titles()`）；`/__dev/intel` 渲染时顺手写到
      `opc_reports/intel_week_YYYYMMDD.md`。模型摘要失败（fallback）时 brief 置空，不编造。
    - 工单 Markdown 的「行业动态」一节先摆 **今日方向（模型总结）** + 主题分布，链接退到后面当依据
      （只有链接时读者还得自己点开才知道风向）；没有 brief 时明说「没有给出总结」，不编。
    - 主题关键词规则在 `intel._THEME_RULES`，顺序会影响归类（例：「毕业生平均工资」要先命中
      「薪资就业」再是「校招政策」）；`tests/unit/test_intel_round2.py` 锁着。
34. **每天自动跑 = Windows 任务计划两条触发 + `--run-once` 当天去重。**
    `services/autorun.py` 用 `schtasks` 注册 `ZhituAI-RunOnLogon`（ONLOGON）和 `ZhituAI-Daily0800`
    （DAILY 08:00），命令 = 当前 exe（或 `pythonw.exe app.py`）+ `--run-once --dev`。
    `--run-once` 在 `app.py` 的 `__main__` 最开头接管：不开端口、不开浏览器；先查
    `iteration_log.has_today_record()`，今天已有工单记录就直接跳过（一天只跑一次——登录 + 08:00
    两条触发不会跑两遍）。`config.DEV_MODE` 把 `--run-once` 也算开发者端。
    开关状态在 `%USERPROFILE%\.zhitu_ai\autorun.json`；页面只读它、不每次跑 schtasks。
    开发者端「总览」页有「每天自动跑」开关。**测试里绝不要真的调 `schtasks`**（mock `autorun._run`）。

35. **工单要「能开工」：反馈类条目不是把原文抄进来就完事（2026-12-31 修）。**
    - 用户建议（P1）不再假装有文件：「改哪个文件」写「待定：先出方案（建议类，用户没指定文件）」，
      「怎么自己验证」写「先按用户原话出方案（截图）→ 确认后再改；改完对照原话核对并截图」；
      阻塞 bug 仍 P0，文件列写「待定：先复现/定位」。
    - 反馈条目的 detail 带上反馈池里本来就有的信息：提出于/已等 N 天、反馈编号、来源页面、
      手动排入时间、分析结论（verdict + verdict_why）、工作量估计、预期收益。
    - 来源标签按条目给（`_normalize_item` 现在接受条目自带的 `checker_title`）：`用户反馈 · 建议` /
      `用户反馈 · 阻塞问题`；`user_reports.TITLE` 改成中性的「用户反馈」。
    - 只有 >3 条时才出「今日聚焦」（≤3 条时它和行动表重复）；表头加了「概况」一行
      （检查器数 / 待办数 / P0-P1-P2 / 未判定 / 出错）。优先级列写成「P1（本周做）」。
    - 说明里的检查器数量与情报来源措辞同步（5 个检查器；Google News / 牛客 / GitHub）。
    - 开发者端「每日工单」页的 detail 用 `white-space: pre-line` 才把多行显示开；`test_workorder_actionable.py` 锁着。

36. **模板里的 `<script>` 不能贴进 `{% block scene_mode %}` / `{% block title %}`（反馈收件箱踩过）。**
    重叠合并把同一段 `<script>` 贴进了这两个 block，渲染成 `<body data-scene="calm<script>…`，
    `class="dev-page"` 漏成页面正文、整页导航失去 `.dev-page` 样式——页面看起来「不太对劲」。
    `{% block scene_mode %}calm{% endblock %}` 必须干净收尾；脚本放在 `{% block content %}` 里、DOM 元素之后
    （IIFE 里 `getElementById('fbStats')` 在元素前取不到会直接 return）。`test_dev_pages_clean.py` 锁着：
    每个 dev 页渲染出来的 body 必须是 `<body data-scene="calm" class="dev-page">`。
37. **开发者端各页的「这一页回答：…」导语栏已按作者要求全部删除（2026-12-31）。**
    15 个模板都删了；不要再加回去。页面由标题 + 表格本身说明在回答什么。

38. **S-20261104-01「知识库优化」已落地（2026-12-31，作者批准方案后实施）。**
    - 首页入口「它凭什么这么判断」改名「知识库」，副文案改成「AI 的判断依据：…可以查，也可以改」；
    - /kb 页：标题「知识库」+ 副标题；导语压成一句；去掉「刷新」按钮与每张卡右上角的 n/8 序号；
      卡片里的建议不再 60 字截断（整段显示成 `.kb-advice` 灰底块），关键词也不截断；
      列表 960→1080、右栏 300→280 并吸顶（`@media (max-width:1024px)` 变单列）。
    - 新增 `tests/unit/test_kb_layout.py` 锁着；反馈 S-20261104-01 已标「已修复」并重跑流水线确认从工单消失。
    - 这个流程（工单 → 先出方案截图 → 作者确认 → 改 → 标已修复 → 重跑确认消失）就是 4.5 那条闭环的一次实跑。

39. **行业动态 → 产品建议（模型提的，单独一栏，待确认）。**
    - `services/intel_suggest.py`：模型读「今日方向 + 当天情报 + 当天工单现状」→ 2~3 条建议
      （title / why=依据 / files / verify），存 `opc_reports/intel_suggestions.json`（带 date，跨天失效）。
    - 生成时机：流水线 ticket 节点（两条分支汇合后）调用；失败只记原因，不影响工单落盘。
      工单 Markdown 里是独立小节「行业动态带来的建议（模型提的，待开发者确认，未进上表）」，
      放在「行业动态」之后、「说明」之前——**绝不进 merged**。
    - 开发者端「每日工单」页有同名一栏 + 每条一个「写进工单」：POST `/__dev/daily/suggest/accept`
      → 从当天列表拿走这条 → `feedback.create(kind="idea", source="dev")` + `queue_for_workplan`
      → 点「只重新自查」后才以「用户建议」身份进「要动手的事」。
    - 周报「和工单的关系」措辞：`workorder_days`（有记录的工单天数）与 `workorder_total`（待办条数）分开；
      有记录但 0 条待办写「最近 7 天有 N 天工单记录，但都是 0 条待办」，不再说成「没有工单记录」。
    - 测试：`tests/unit/test_intel_suggest.py`（10 条）。

40. **叫法统一（2027-01-01 作者确认）：整条叫「流水线」，按钮两个：「跑一次」/「只重新自查」。**
    - 整条 4 阶段运行（采集→筛选 ∥ 自查 → 工单）一律叫 **流水线**：导航、页面标题、按钮、文档里的
      「自检流程」都改掉了；第 ③ 阶段仍叫「自查」，5 个检查器叫「检查器」；
      「完整自检（含单元测试）」是另一个按钮（5 个检查器 + 单元测试），保留原名。
    - 动作只有两个：**「跑一次」** = 整条流水线（`POST /__dev/pipeline/run`，会抓情报、调两次模型）；
      **「只重新自查」** = 只跑 5 个检查器并刷新工单（`POST /__dev/daily/run`，不抓情报、不调模型）。
      每日工单页与流水线页都有这两个按钮（旧「立即重跑」「重新生成工单」都并到「只重新自查」）。
    - 顺手修的事实错误：每日工单页抬头还写「四个检查项并行跑…只读仓库」——实际是 5 个检查器 +
      `user_reports` 读本机反馈池；`web/opc.py` 的「四个检查器」提示也改成不写死数字。
    - 测试：`tests/unit/test_run_actions.py`（4 条）。

41. **首次运行体验（2027-01-01，P0-1）：三步拿 Key + 不用 Key 的「示例体验」。**
    - 首页无 Key 卡片：3 步引导（去哪申请 → 复制 sk- → 粘贴，自动识别平台），
      还有「示例体验」入口（`/example`，`templates/example.html` + `examples/sample_experience.json`，
      手写的诊断 + 追问样例；`config.resource_path` 读，打包后也在；读不出来页面会说明，不 500）。
    - 示例页写明「不是 AI 现场跑出来的，也不是你的简历」；有 Key / 没 Key 两个 CTA；
      训练场入口仍写着「不用简历」；`/example` 是不用 Key 就能看的唯一产品页。
    - `config.check_api_key()` 的 no_key 提示多指向「示例体验」；失败白话提示本来就有（invalid/quota/timeout/network）。
    - 顺手修了真实 bug：`templates/diagnosis.html` 的 `{% block title %}` 没闭合，把 `<style>` 吞进 `<title>`
      （标题带出 CSS 文本、`.basis` 样式全部失效）→ title 块闭合，style 移进 content 块；加测试锁住。
    - 注意：`templates/opc_pipeline.html` 那个 `{% block scene_mode %}` / `{% block title %}` 的坑（第 36 条）同源，
      改模板后至少要查一次渲染出来的 `<head>` 和 `<body>`。
    - 测试：`tests/unit/test_first_run.py`（7 条）。

42. **余额提示（2027-01-01）：首页显示当前服务商还剩多少额度。**
    - `services/balance.py::check()`：按 base_url 主机名认 **DeepSeek 官网**（`/user/balance`）
      与 **硅基流动**（base + `/user/info`）；取总余额（`total_balance` / `totalBalance`）；
      `LOW_BALANCE=1` 标「偏少」，≤0 标「需充值」；失败/超时/返回看不懂 → ok=False「余额暂时查不到」，不抛。
    - 内存缓存 5 分钟（失败 1 分钟）；只对同一家余额接口发请求，Key 不发给别家。
    - `GET /api/balance`（`web/home.py`）给首页 JS 用；**页面里不写死数字**；没 Key / 自定义地址 /
      其它平台 → `supported=False`，首页不显示余额（不编数字）。
    - 实测（本机 DeepSeek，0.2 秒返回）：「余额 ¥58.66」。
    - 测试：`tests/unit/test_balance.py`（10 条：解析 / 缓存 / 兜底 / 路由 / 首页挂钩）。

43. **追问打磨 T1/T2（2027-01-01）：为什么问这个 + 收尾理由。**
    - `decide_followup` 的 JSON 多两个**可选**字段：`why`（need=True，≤30 字）、`reason`（need=False，≤30 字）；
      模型没给就不放这两个键（旧的两键断言 / 调用方不受影响）；`max_tokens` 400 → 500。
    - `interview_flow.maybe_followup`：追问 turn 上带 `why`（仅非空时，旧 mock 的 turn 形状不变）；
      收尾时写 `exchanges[*].closing_reason`：模型 reason → 「已追问到上限（N 轮）」→
      「这题没有可继续追问的考察点」→ 默认「面试官没有再追问」；用户点「够了」/「这题先跳过」/
      「没有补充」各有自己的原因。`finish_exchange(ex, reason="")`。
    - `interview.html`：追问气泡下「为什么问这个：…」；上一题收尾后页首「上一题：<reason>」；
      done 时「最后一题：<reason>」；② 块用 `closing_reason`（旧的「足够具体」硬编码删了）。
    - 测试：`tests/unit/test_followup_why.py`（13 条）。T3 见第 44 条。

44. **追问打磨 T3（2027-01-01）：报告逐题补上「这题的追问过程」。**
    - `web/interview.py` 新增 `_turns_by_qid(exchanges)` → `{qid: {turns, closing_reason}}`；
      两处 `report.html` 渲染（评估完 & 回溯 /interview）都传 `turns_by_qid`。
    - `report.html` 逐题卡片在点评后加 `<details class="qa-turns">`：标题「🔄 这题的追问过程（追问 N 轮）· <closing_reason>」，
      展开是完整对话（你的回答 / 追问气泡 + T1 的「为什么问这个」/ 补充 …）；没被追问的题不出现。
    - `style.css` 加 `.qa-turns` 样式。测试：`tests/unit/test_report_threads.py`（2 条）。
    - 注意：报告首屏的「展开完整报告」本来就默认收起，T3 的内容在折叠区里；快照要把
      `<details class="report-more" id="reportMore">` 与 `.qa-turns` 都加 `open` 才看得到。
    - 2027-01-01 修布局（作者反馈：展开后旁边那张没展开的卡被拉长、展开的这张挤在 340px 里）：
      `.qa-grid` 加 `align-items: start`（网格行不再把卡片拉成同高）；
      `.qa-card:has(.qa-turns[open]) { grid-column: 1 / -1; }`（展开追问过程时这张卡横跨整行）；
      展开时 `.qa-turns-body` 的 max-height 46vh → 55vh。测试加了 CSS 断言。

45. **T4 窄屏/手机能做完一轮面试（2027-01-01）。**
    - 验证方法有个坑：Windows 无头 Edge/Chrome 的最小窗口宽约 492px，直接 `--window-size=390`
      会把布局按 492 渲染再裁图 → 看起来像「整页溢出」；**把快照塞进 390px 的 iframe（srcdoc，CSS 先内联）再截图**，
      页面里读 `documentElement.clientWidth/scrollWidth` 也能看到实际视口。
    - 实测 360 / 390 下：面试页三种状态（首次作答 / 待答追问 / 全部答完）clientWidth = scrollWidth，
      无横向溢出，按钮可点；训练场首页也正常。
    - 新加 `@media (max-width: 480px)`：`.mode-switch` 允许换行、`.mode-pill` 不拆词（nowrap、12px）、
      标题/步骤条/气泡略收、小屏按钮等分、textarea 最小高度 120px、页脚 12px。
    - 测试：`tests/unit/test_mobile_view.py`（3 条）。Roadmap 的「移动端面试练习视图」打勾（浏览器打开即可，不是原生 App）。
46. **T5 追问演示 GIF（2027-01-01）。**
    - `docs/screenshots/followup.gif`（960×645，3 帧，约 8 秒）：提问+回答 → 追问（带「为什么问这个」）→
      下一题（顶部「上一题：…」）。帧由真/模拟快照经 `tools/shot.py` 截出，Pillow 合成；
      README 中英在 Screenshots 表后引用；Roadmap 的「面试追问演示 GIF」打勾。
    - 注意：GIF 不是交互录屏，只是三个状态的顺序切换；生成脚本在会话工作区，不在仓库。

47. **手机适配补完（2027-01-01）：三个结果页 + 宽表格改卡片。**
    - 用 390px iframe 视口验了诊断结果 / 岗位匹配 / 简历优化：整页不横向溢出；
      但诊断的问题清单、匹配的缺失关键词表、示例体验的问题清单、反馈页的「我提交过的」
      在手机上原来要靠横向滑（全站 `.container table` 的 nowrap+scroll 规则）。
    - 这四张表加 `.table-cards` + `<thead>/<tbody>` + 每格 `data-label`；
      `@media (max-width: 640px)` 下：表头隐藏、每行变一张小卡片、每格前面用 `content: attr(data-label)` 标列名；
      桌面端不变（≥641px 仍按表格滚）。
    - 测试：`tests/unit/test_mobile_view.py` 增 2 条（模板带 table-cards/data-label/thead；CSS 规则）。

48. **步骤 3 改版（2027-01-01）：AI 按简历推荐方向/岗位，选岗位生成「典型要求」；保留粘贴 JD。**
    - 作者确认的方案（B+C）：不内置岗位库；模型只给「典型/通用要求」（非实时招聘信息）；
      「去平台搜」只拼搜索链接（只带岗位名，不带简历）；自己粘贴/上传 JD 永远保留。
    - 新模块 `services/job_reco.py`：`recommend()`（3 个方向 + 每方向 2~3 个岗位，理由引用简历）
      与 `typical()`（岗位职责/任职要求/加分项 + confidence + caveat）；
      提示词硬约束：不许编公司、薪资、人数、时间、「正在招聘/急招」；命中这类词时补一句「请以实际招聘页为准」；
      `platform_links()` 生成 实习僧/牛客/BOSS直聘/猎聘/智联/前程无忧/应届生 的搜索链接。
    - 路由（web/flow.py）：`POST /jd/recommend` → 存 `data['job_reco']`；`POST /jd/typical` → 存
      `data['jd_draft']` + `data['job_choice']`（jd_source=ai_typical；confidence/caveat）；均先过 `check_api_key`；
      `GET /jd` 传 reco / choice / search_links，取 `jd_draft or jd` 预填文本框。
    - 模板 `jd.html` 重写：步骤 3 · 选岗位方向；方向卡片（理由）+ 岗位按钮；已选行 + 「建议去真实招聘平台搜索
      对应岗位的真实招聘信息，获取JD」+ 七个平台链接；「或者：自己上传/粘贴岗位 JD」保留原表单与示例按钮。
      diagnosis.html 的按钮改「下一步：选岗位方向 →」；match_result 的「换一个 JD」→「换岗位 / 换 JD」。
    - `services/session_keys.py`：换简历清 `job_reco/job_choice/jd_draft`；换 JD 清 `job_choice/jd_draft`（保留推荐）。
      `runlog.ACTION_LABELS` 加 job_reco=岗位推荐 / job_typical=岗位要求。
    - 下游 `/jd/match` 及之后（匹配/面试/优化）零改动：JD 还是同一个文本框提交。
    - 测试：`tests/unit/test_job_reco.py`（24 条）：推荐/典型要求解析与失败路径、平台链接、失效表、/jd 路由渲染。

49. **启动时中文字体自检（2027-01-01）：缺字体时导出页先说人话。**
    - `services/export.py`：新增 `cjk_font_status(force=False)` → `{ok, label, path}`（结果缓存）；
      候选字体补上 macOS（PingFang / STHeiti）和 Linux 文泉驿；`_register_cjk_font()` 改用它，
      全无时回退 Helvetica（与旧行为一致）；新增 `PDF_FONT_MISSING_HINT` 白话文案（建议改用 Word）。
    - `app.py`：启动时（`__main__`）调用一次自检，缺字体打印一行 `[字体] ...`；
      context processor 注入 `pdf_font_ok` / `pdf_font_hint`。
    - 模板 `optimized.html` / `report.html` / `progress.html`：`{% if not pdf_font_ok %}` 在下载按钮上方
      显示提示；字体正常时不显示。
    - 测试：`tests/unit/test_pdf_font_notice.py`（7 条）：探测/缓存/回退 Helvetica、候选覆盖三平台、
      三页缺字体有提示 / 字体正常无提示、模板含变量。

50. **P1 闭环走查（2027-01-01）：报告三条动作 → 逐题训练 → 优化简历 → 导出。**
    - 走查结论：链路本身是通的（动作卡锚点都在；/report/answer、/report/train、
      /api/analyze?action=optimize → /optimize、四份导出的 200 都验过；
      「再来一遍」也会清掉旧 answers/report/train）。修了三个不顺手点：
    - ① 动作卡跳到 #qa-N 时，JS 里顺手把这题的「深度训练」折叠框打开（只开训练框，
      不开「看示范」——那会立刻触发一次模型调用）；
    - ② `.qa-card:has(.answer-demo[open])` / `.qa-card:has(.train-box[open])` 也横跨整行
      （和追问过程同一套写法）：示范长回答与训练输入框不再挤在 340px 格子里；
    - ③ 「展开完整报告」折叠区末尾（保存到本机之后）再放一组「下载报告 Word/PDF + 下一步：优化简历」：
      在底部练完/看完不用滚回顶部找出口。
    - 测试：`tests/unit/test_report_loop.py`（4 条）：动作卡锚点、底部出口重复同一组动作、
      JS 自动开训练框、CSS 横跨整行。

51. **前端流式接线收尾（2027-01-01）：报告页「看示范 / 深度训练」改成 SSE 真逐字。**
    - 一接就发现 `/report/answer/<qid>/stream` 在 import 一个**从没定义过**的 `generate_model_answer_stream`
      （同步时代没暴露）；现补上：与 `generate_model_answer` 共用 `_model_answer_user_prompt`，走 `chat_stream`
      （max_tokens 700 / temp 0.5）。真模型实测：145 块 / 261 字，首块 3.94s，整段 4.8s。
    - `templates/report.html`：`.train-form` 与 `.answer-demo` 都改用 `ZT.streamSSE(.../stream)` 逐块 append；
      `onDelta` 首块时把「正在思考」气泡换真内容，`onDone/onError` 清等待气泡；旧的 `typeText` 假打字机与同步 fetch 删掉。
      同步接口（`/report/train/<qid>`、`/report/answer/<qid>`）保留作兜底。
    - 面试答题继续走同步页（决定）：`/interview/answer_stream` 是「同步判定完再整块吐」（无逐字收益），
      切状态还要整页重渲染、且它把 idx 钉住与同步路由行为不同；`templates/interview.html` 里没人调的
      `appendStream` 也清掉了（注释写明原因）。
    - 4.3 第 12 条「跳转时机」这次用不上（两个流式流程都不跳转）；以后若接 answer_stream，用
      「收到最后一块后 500ms 空闲定时器再跳」/服务端最后事件带地址。
    - 测试：`tests/unit/test_report_stream.py`（10 条）；`test_typewriter_complete.py` 的报告页用例改成
      静态检查「逐块都拼上」（typeText 已删）；共 103 文件 / 966 条。

52. **更多可切换的模型服务商（2027-01-01）：智谱 GLM / Kimi / 通义千问 变内置。**
    - `config.PROVIDER_DEFAULTS` 加 `zhipu`（open.bigmodel.cn/api/paas/v4 · glm-4-flash）、
      `moonshot`（api.moonshot.cn/v1 · moonshot-v1-8k）、`dashscope`（dashscope.aliyuncs.com/compatible-mode/v1 · qwen-plus）；
      模型名与 `CUSTOM_PRESETS` 保持一致（预设仍保留 6 个：Kimi/智谱/通义 可以继续给自定义端点/代理用）。
    - `_PROVIDER_DISPLAY` 补三家（名称 / 控制台 / 申请提示）；`app.py` 的 `provider_options`、`provider_choices` 带上三家
      （首页「去 X 或 Y 注册」会列出 5 家；设置页下拉 5 内置 + 其它平台）。
    - `resolve_provider` 对新内置加了护栏：**只认「明确存给这一家的 Key」**（或旧配置没有 provider 字段时那把），
      绝不把硅基流动/DeepSeek 的 Key 发到智谱/Kimi/通义（会 401，还可能泄露密钥）。
    - 首页文案：不再说「不用选平台、会自动识别哪家」（自动识别只认 DeepSeek 的 hex Key）；改成
      「DeepSeek / 硅基流动的 Key 会自动识别；其它平台在「换平台」里选」。`api_key` 保存时若 Key 是猜的平台且 401，
      提示里多一句「如果是智谱 / Kimi / 通义 的 Key，回首页点『换平台』选对平台再试」。
    - 余额查询仍只覆盖 DeepSeek 官网 / 硅基流动（其它服务商首页不显示余额；`services/balance` 按 base_url 主机名判断）。
    - 测试：`tests/unit/test_builtin_providers.py`（10 条）：默认值/展示文案/解析/防串 Key/保存/首页下拉；
      `test_custom_provider` 的首页提示断言跟着新文案改。

53. **手机小遗留收尾（2027-01-01）：简历编辑表单 / 复盘页 / 诊断「判断依据」。**
    - 390px iframe 实测：三页整页都不横向溢出；但 `/resume/result` 的 `.edit-fields` 表格
      受全站 table 的 `white-space: nowrap` 影响，教育/实习/项目里的第 2、3 个输入框被挤到屏外（要横滑才看得到）。
    - `@media (max-width: 640px)`：`.edit-fields` 改「label 小字在上、整行输入框在下」，
      每个输入框 `display:block; width:100%`；`input[type=text], textarea` 统一 16px
      （iOS Safari 对 <16px 输入框聚焦会自动放大页面）。
    - `@media (max-width: 600px)`：顶栏 `flex-wrap`；`.brand` 不拆词（以前有『面试复盘』徽章时
      「职途 AI」会被挤成两行）；`.tagline` 独占一行（order:10, flex-basis 100%）。
    - 截图：`shots_20270101/mobile_resume_edit.png`、`mobile_history.png`、`mobile_basis.png`（390 宽裁剪）。
    - 测试：`tests/unit/test_mobile_leftovers.py`（5 条：三条 CSS 规则 + 简历编辑页全字段渲染 + 复盘页渲染）。

54. **审核修复（2027-01-01，Claude Code 只读评审 B+ 后的第一批 P1/P2）。**
    - P1-1 会话清理可达：`app._get_session()` 开头调 `_cleanup_expired()`（以前只有两个同步路由调，
      而它们被 data-async 拦到 /api/analyze 了）——任何页面/接口摸过会话就顺手回收（含缓存）。
    - P1-4 跨站：`/reset`、`/api_key/reset` 改 POST（base / optimized / progress 三处改 form 按钮；
      相关测试改 post）；`_reject_cross_site_write` 覆盖所有非 GET/HEAD/OPTIONS、比对 Origin 端口
      （只认当前请求端口或程序端口），并新增 Host 校验（只认 127.0.0.1 / localhost / ::1，防 DNS 重绑定）。
    - P1-2 预算：`LLM_TIMEOUT_SECONDS` 60→45、`LLM_MAX_RETRIES` 4→3（单次 chat 最坏 ~140s）；
      `thinking.MAX_TASK_SECONDS` 改为按预算推导（45×3×2+60=330s）；`complete_task` 不再把 error 翻成 done；
      `llm.chat` 的「输出预算翻倍」不消耗网络重试次数（否则 3 次到不了 4000）；评估外层重试只对
      「输出解析失败」类错误，不再对 network/timeout/auth/quota 再试；前端 90s stall 不再停轮询
      （只提醒一次、继续等），并在 error/404 分支清掉 stallTimer。
    - 重复扣费：`thinking.start_task(action, sid, fingerprint)` 在途去重；`/api/analyze` 对表单+文件算
      sha256 指纹，同一 sid + action + 输入 正在跑时复用 task_id。
    - P2-6：`balance._endpoint` 改 `urlsplit(...).hostname ==` 精确比较（防 `api.deepseek.com.evil` 这类伪装）。
    - P2-8/9：app.py 头注释改为准确的「默认不落盘 + 白名单」；轮询不再每次 print；
      docs/RELEASE.md 与 HANDOFF 状态表数字/日期更新（107 文件 / 1001 条 / exe 82MB）。
    - 未做（记录在案）：同步/异步三份实现合并（P2-5）；把 tests/ 移出 exe（dev 的「完整自检（含单元测试）」还要用）；
      「文案锁」测试的大规模改写（只补行为测试：清理可达、流中断、双击并发）。

55. **同步/异步合并（2027-01-01，审核 P2-5）：动作实现收进 `services/flow_actions.py`。**
    - 新增 `services/flow_actions.py`：`extract` / `diagnose` / `match` / `resolve_jd` / `questions` / `evaluate` / `optimize` /
      `build` / `apply_resume_edit`——校验、缓存、会话写回、失效、记账、轨迹都在这；两条路径只差「渲染/阶段+URL」。
      错误统一抛 LLMError（调用方照旧各自 flash / 写 error 状态；KB 为空仍由调用方按 detail 处理）。
    - 新增 `services/trail_util.py`（`job_title_from_jd` / `safe_append_trail`，从 web/common 挪来——
      services 不能反向 import web；web/common 保留同名 re-export，旧导入路径不变）。
    - 改动的调用方：`routes_analyze._run_*`（6 个 runner 大幅变薄，删掉重复的缓存/失效/轨迹代码）、
      `web/flow.py`（step_diagnosis / jd_match）、`web/resume.py`（resume_extract / resume_update /
      resume_build_submit / resume_optimize）、`web/interview.py`（interview_start / interview_submit）。
    - 合并时顺手统一了两处旧漂移：① 同步 /resume/extract 以前没接缓存 → 现在走 flow_actions.extract（有缓存）；
      ② 异步 questions 以前无条件重置答题状态 → 现在与同步一样「同题保留（回来继续答）」；
      ③ 异步 match 换 JD 时补上 drop_sid（与同步一致释放旧缓存）。
    - 测试：`tests/unit/test_flow_actions.py`（12 条）：questions 保留/重置、match 守卫与失效、evaluate 空答案守卫、
      build 失效、两路径确实调用同一 core、异步 runner 不再自己写缓存。

56. **干净评审（2027-01-02，`claude --bare` 全新会话、极简提示）的修复。**
    - 说明：第一次评审我给的提示词太长（项目简介 + 最近迭代 + 关注点），且跑在带 hooks/auto-memory 的环境里；
      这次用 `--bare` + 只给仓库路径/只读/输出格式，重新评了一遍（同分 B+ / 7.5，无 P0，新挖出几条）。
    - P1-1 `ZT.streamSSE`（base.html）：加 `failed` / `finished` 两个一次性标志 —— 收到 error 后不再回调 `onDone`、
      并 cancel reader；非 2xx 用 `resp.text()` 解析 `{error}` 把服务端文案带出来（以前 throw 被同级 `.catch`
      吞成“请求失败”）。报告页不再把失败的半截范文标成已加载。Node 行为测试在 `tests/unit/test_clean_review_fixes.py`。
    - P1-2 `web/system.py` 的 `_verify_saved_key` 改用 `override`（timeout=15s、retries=1）：以前对端挂起时
      `POST /api_key` 会卡 ~140 秒。`llm.chat` 对 4xx（status_code 400/401/402/403/404）不再重试。
    - P2-1 `llm._provider_hint` 走 `config.provider_info()`：智谱/Kimi/通义的 401 文案不再说成“硅基流动”。
    - P2-2 `flow_actions.questions()`（重置题目）与 `evaluate()` 都清 `demo_answers`：新一轮面试/重新评估不会
      再看到上一轮的范文。
    - P2-6 文档：HANDOFF 4.3 #12（流式现状）、RELEASE 两个过时勾选、README 保存 Key 的写入描述与超时默认值（45/3）已更新。
    - 另：exe 打包 tests/ 的决定（方案 A 保持现状）写入 ARCHITECTURE 6.1。
    - 未做（留待单独一轮）：P2-3 异步回写版本号、P2-4 有副作用的 GET 改 POST / 拒 cross-site GET、
      P2-5 config.json 原子写；以及“文案锁”测试的大规模整理。

57. **干净评审第二批修复（2027-01-02）：异步回写代数 / 副作用 GET / 知识库写 POST / config 原子写。**
    - P2-3 任务代数：`thinking` 加 `_GENERATIONS`（每个 sid 一个递增代）+ 任务记录 `gen`；
      `run_task` 的线程里设 `_LOCAL.task_id`；`task_is_stale(sid)` 比对当前线程任务的 gen 与
      该 sid 最新代。`flow_actions.ensure_not_stale(sid)` 放在每个动作**写会话之前**——
      看门狗判死 / 同会话起了新任务后，旧线程算完也写不进去（抛 detail=stale 的 LLMError）；
      同步路由无任务上下文，恒不 stale。会话被回收（app._cleanup_expired）或 /reset 时
      `thinking.forget_session(sid)` 清掉代数记录。
    - P2-4 副作用 GET：`app.py` 维护 `_SIDE_EFFECT_GET_PATHS`（/resume/diagnosis、/resume/extract、
      /resume/optimize）；`Sec-Fetch-Site: cross-site` 的 GET 请求直接 403（地址栏/书签是 none，不受影响）；
      知识库 `/kb/api` 的 add/update/delete/move 改为必须 POST（GET 返回可读错误，不写盘）。
    - P2-5 config 原子写：`config._write_config()`（同目录临时文件 + fsync + os.replace + 3 次退避重试）
      ——store/jsonfile 的同类实现不能复用（store.paths 依赖 config，会成环）；save_api_key / clear_api_key
      都走它；`api_key_route` 检查 save_api_key 返回值，写盘失败不再说“已保存”。
    - 测试：`tests/unit/test_clean_review_fixes_2.py`（10 条）：代数取代/同步不 stale/旧任务不写入/
      回收清代数、跨站 GET 403 / 同源放行 / KB 写必须 POST、原子写无残留与失败上报。

58. **干净验收评审（2027-01-02 第二轮，A- / 8.0，无 P0）后的修复。**
    - 评分从 B+ / 7.5 升到 A- / 8.0；它指出的 3 个 P1 我逐条核过、属实（两条是上一轮修复自身的盲区）：
      P1-1 任务代数按会话 → 同会话两个标签页跑不同动作会互相判死；P1-2 `_run_extract` 在
      `ensure_not_stale` 之前写 `resume_raw`/`invalidate`、`match` 的 `drop_sid` 也早于守卫；
      P1-3 跨站 GET 保护按路径白名单漏了 `/interview/start`、`/health` 等会调模型的入口。
    - 修法：代数改按 `(sid, action)` 记（`thinking.new_task`/`task_is_stale`/`forget_session`）；
      `match` 的 `drop_sid` 前、`_run_extract` 写 `resume_raw` 前都加 `ensure_not_stale(sid)`；
      `app.py` 安全方法改为按 `Sec-Fetch-Site` 判：只放行 `same-origin` 与 `none`（地址栏/书签），
      `cross-site` / `same-site` 一律 403，不再枚举路径。
    - 快修 P2：`base.html` 错误文案改 `textContent`（不再拼 innerHTML）；`balance._get` 用
      禁止重定向的 opener（30x 不再带着 Authorization 跑）；`analyze_start` 任何上传都先按大小预检
      再整块读入；`docs/ARCHITECTURE.md` 目录数字改实测（36/11/40/6）；`opc_intel.html` 占位文案
      与 `demo/snapshot/intel_cache.json` 换成当前在用的中文源（保持 4 源 / 34 条 / 6 条摘要的形状）。
    - 未做（记录）：P2-2 会话 dict 的并发锁（注释已说明是容器级保护）、P2-5 `decide_followup` 吞 401/余额
      异常（要改错误语义，单独排）、P2-7 测试与实现细节耦合（维护成本，逐步替换）。

59. **第三轮干净评审（2027-01-02，B+ / 7.5）后的修复。**
    - 说明：干净的 `claude --bare` 评审在 A-（8.0）与 B+（7.5）间波动，三次都无 P0；
      每轮都会找到更深一层的 P1。收敛标准定为「无 P0 且不再出现新 P1」。
    - P1-1 输入版本（epoch）：`thinking` 加 `_EPOCH`，简历/JD 内容一变就 +1
      （`session_keys.invalidate` 对 resume/build/jd 且带 sid 时；`flow_actions.match` 换 JD 时）；
      `new_task` 记 `epoch`；`task_is_stale` 同时判：同 (sid, action) 代数、epoch 不一致、
      status 已是 error（看门狗判死后线程跑完也不许写）。`bump_epoch` 会把**当前线程正在跑的
      那个任务**记录的 epoch 一起更新——它是改输入的一方，不能把自己判过期（否则异步
      「保存并去诊断」/build/换 JD 的 match 会自爆）。
    - P2-2 围栏 JSON：`llm.chat` 判截断前先剥 ```json 围栏（合法围栏输出不再白翻倍预算）；
      `MAX_TASK_SECONDS` 公式改为 `LLM_TIMEOUT × LLM_MAX_RETRIES × 4 + 60`（600s）：
      覆盖输出预算翻倍的额外调用 + 外层评估重试。
    - P2-4 预取：`Sec-Purpose` / `Purpose` 含 prefetch/prerender 的 GET 直接 403（同源也不触发）。
    - P2-5 文档：ARCHITECTURE 模块表的行数改「总行数」并全部刷新（44 行），新增
      `docs_stale` 校对（行数与实测/文件存在性）；「先读 app.py 第 355–382 行」改成按符号定位。
    - 未做（backlog）：会话 dict 的并发锁（P2-1）、全局 config/客户端与缓存键含 base_url/provider
      （P2-3）、副作用 GET 改 POST、`web/opc.py` 2082 行拆分、源码模式 KB 写盘、过程注释/死代码清理。
    - 测试：`tests/unit/test_clean_review_fixes_4.py`（10 条）——epoch/看门狗/自更/换 JD、
      围栏 JSON、预取 403、任务预算、ARCHITECTURE 表校对。

60. **收口决定（2027-01-02，第四轮干净评审后）：修 4 条 + 记已知限制，不再无限重审。**
    - 也请干净评审（cc）对收敛标准发表意见：同意大方向；指出 4 条「真实 bug 必须修」——
      跨服务商 Key 回退、换 Key 先验后写、异步错误结构化、去重指纹带输入版本（本批已全部修）；
      并提醒 `SILICONFLOW_BASE_URL/MODEL` 环境变量对所有服务商生效 → 已在 README 写明口径。
    - 本批修复：① `config.resolve_provider` 两家历史内置不再回退异家 `cfg_key`/`ds_key`；
      ② `/api_key` 保存前快照整份配置，验证 auth/no_key 失败时写回快照（不再 clear、不再写 api_key_reset），
      回滚失败会明说；③ `thinking.fail_task`/`get_task` 支持 `error_link`/`error_link_text`，KB 为空给
      纯文本 message + `/kb` 链接，`base.html` 用 DOM 生成 `<a>`（不再把 `<a>` 拼进 message）；
      ④ `/api/analyze` 去重指纹加 epoch；HANDOFF 第九节数字与描述同步（40 个 services / 11 个 web / 600s）。
    - 停的规则（与 cc 一致）：不再以「评审再无发现」为终点；阻断条件只认 ①密钥/隐私泄露、
      ②默认流程可达的数据写错、③上一批修复的回归；其余进 backlog。本批修完只做一次干净评审。
    - **已知限制（v3.0.0 接受，v3.1 处理）**
      · 双标签页跨动作并发写回：epoch 只覆盖输入变更，questions 替换与运行中的 evaluate 仍可能交错；
        复现：两个标签页同时出题与评估；后果：展示可能对不上（数据不丢、可重跑）；
        可接受：本地单用户、单标签页使用假设；护栏：`test_clean_review_fixes_4`（epoch/stale）、
        `test_clean_review_fixes_2`（任务代数）；v3.1：会话 `data_rev` + 写回 CAS。
      · 面试/训练 POST 无轮次令牌：刷新或返回重提会多判定一次、或把同一段答案记到下一题；
        后果可见、可重答；护栏：提交即禁按钮（base.html）；v3.1：`turn_token`。
      · 付费/改状态的 GET（/interview/start、/resume/extract、/resume/optimize、/resume/diagnosis、/health）：
        已有跨站/同站/预取 403，同输入命中缓存；同源刷新仍会重跑（可能覆盖手工编辑或追加轨迹点）；
        v3.1：改 POST + 303。
      · 会话 data 的锁是容器级的（单用户单标签页可接受）；v3.1：per-sid 锁。

61. **发布收尾（2027-01-02，冻结代码 HEAD `d45bc63`）：评审归档 + lock + 干净环境复跑 + 真 Key 主流程。**
    - 评审证据进仓库：`docs/reviews/`（维护者评价 / 独立评审 cc 原文 / 发布前总审查意见）+ `README.md` 索引；
      `.gitignore` 的 `docs/*` 白名单加了 `!docs/reviews/` 与 `!docs/reviews/*.md`。
    - 依赖锁定：新增 `requirements.lock`（33 个运行时组件 = THIRD_PARTY_NOTICES.md 第 1 节 = 本机构建环境；
      PyInstaller 6.22.2 是构建工具，见 notices 第 2 节）；README 快速开始补了 `pip install -r requirements.lock`。
    - 干净环境复跑（日期 2027-01-02）：
      · 全新 venv + `requirements.txt`（解析到 openai 3.77.0 / reportlab 5.2.0 / pillow 13.0.0 等更新版本）
        → `python app.py` 启动，`/`、`/kb` 均 200；1058 tests OK（197.7s）。
      · 全新 venv + `requirements.lock`（exe 同一套版本）→ `python app.py` 启动，`/`、`/kb` 均 200；
        1058 tests OK（200s 左右）。
    - 真 Key 主流程（02:41，DeepSeek 官方 Key，临时数据目录，样例 examples/sample_resume_ops.txt +
      sample_jd_ops.txt）：上传粘贴 → 抽取 3.9s → 诊断 7.8s → JD 匹配 4.7s → 出题 3.2s → 答题 0.8s →
      评估 5.2s → 优化 26.1s → 导出报告 Word 37,142B / 优化稿 Word 36,867B；10 步全过（脚本与结果在
      `D:\builds\zhitu-ai\real_key_flow.py` / `real_key_flow_result.json`）。
    - 许可核对时发现 `licenses/` 缺 `pypdfium2-5.13.0/`（THIRD_PARTY_NOTICES 第 1 节有它、第 4 节也说了要带）——
      已从安装的 wheel 元数据原样拷贝（19 个文件：`LICENSES/` + `data/windows_x64/BUILD_LICENSES/`），并更新 notices 日期/说明。
    - RELEASE.md 勾选：主流程、干净环境复跑、许可/依赖版本核对、examples 隐私复核；并新增第九节收尾记录。
    - exe SHA256 `493ABF463F93A7D1ECE230C3DBC2546E5C80E4E5DE138358161A8B661E6D57EE`（82,098,331 字节；dist 与桌面 exe 一致，由 02:00 的同一份代码 HEAD 构建）。
    - 仍未做（写第 61 条时）：`git tag v3.0.0`、GitHub Release / exe 上传 / SHA256、演示视频、试点数据、发布后 24h。
  → **2027-01-02 13:06 已发布**：tag `v3.0.0` = `b26953a`，Release https://github.com/SSChara007/zhitu-ai/releases/tag/v3.0.0
  （附件 `zhitu-ai-v3.0.0.exe` / `zhitu-ai-v3.0.0-windows.zip` / `THIRD_PARTY_LICENSES-v3.0.0.zip`）；
  演示视频、试点数据、发布后 24h 仍未做，见第 62/63 条。

62. **发布 v3.0.0（2027-01-02）：tag + GitHub Release + 三个附件 + 发布后一致性校验。**
    - tag `v3.0.0`（annotated，指向 `b26953a`，即发布收尾提交；代码 HEAD 仍是 `d45bc63`）已推到 origin。
    - GitHub Release：https://github.com/SSChara007/zhitu-ai/releases/tag/v3.0.0 （2027-01-02 13:06 UTC+8，非草稿）。
      正文：改了什么 / 升级注意 / 已知问题（v3.1）/ 快速开始三行 / 附件校验 / 许可与隐私。
    - 附件（GitHub 附件名会剥掉中文，所以用 ASCII 名；API digest 与本地一致）：
      · `zhitu-ai-v3.0.0.exe` 82,098,331 字节，sha256 `493ABF46…6D57EE`（= 本地 `职途AI.exe` / 桌面 exe）；
      · `zhitu-ai-v3.0.0-windows.zip` 81,642,680 字节，sha256 `0FBAFC6A…3F6F`（桌面用户 zip 同步重建，
        补进了 LICENSE / THIRD_PARTY_NOTICES.md / licenses/，使用说明版本行改为 2027-01）；
      · `THIRD_PARTY_LICENSES-v3.0.0.zip` 119,606 字节，sha256 `C7776516…040D`。
    - 发布方式备注：机器没装 gh，Release 走 GitHub REST API（token 取自 git credential manager，未落盘/未打印）；
      release 先建草稿 → 传附件 → PATCH 去掉草稿；API 直接用 api.github.com 通的，没改 hosts。
    - 发布后一致性：GitHub API 的 asset digest 与本地 exe 的 SHA256 一致；本机直连 release 下载很慢
      （420 秒只收到 6.3MB，环境网络原因），完整下载复跑留待正常网络下。
    - 仍待做：演示视频、试点数据导出与脱敏、发布后 24h 的首日反馈记录（本文件「下一步候选」）。

63. **发布后基线（2027-01-02 18:17，发布后约 5 小时）。**
    - Release 附件下载数：`zhitu-ai-v3.0.0.exe` 3 次、`zhitu-ai-v3.0.0-windows.zip` 1 次、
      `THIRD_PARTY_LICENSES-v3.0.0.zip` 1 次（主要是发布当天自查下载与并行断点下载的计数）；
      仓库 traffic（14 天）：views 1 / clones 1685（CI/本地构建导致）。
    - 发布正文已修正一处文案错误（只改 Release 正文，未改代码）：「有副作用页面带缓存」→
      「有副作用页面禁止缓存（no-store，全局 after_request 统一加 Cache-Control）」，与 app.py 的 `no_cache` 一致；
      另把「同输入命中缓存」明确为「同输入命中服务端结果缓存」。
    - 首日（24h）反馈记录：**待补**（2027-01-03 13:06 之后）。收集反馈时只记录分类/现象，
      不收集 Key、简历正文或 `.zhitu_ai` 数据；只有“无法启动 / 数据丢失 / 安全问题”才考虑 v3.0.1。
    - 演示视频：待维护者决定（录 60 秒无 Key 示例体验，或把该项标为“v3.0.0 不做，留待 v3.1”）。
    - 当天验包（2027-01-02 18:2x）：`zhitu-ai-v3.0.0-windows.zip`（= Release 附件，SHA256 `0FBAFC…3F6F`）
      解压到干净目录：使用说明、示例文件、LICENSE、THIRD_PARTY_NOTICES、licenses（33 目录）；包内 `职途AI.exe` SHA256
      `493ABF…6D57EE` = Release 的 exe；用它以 `ZT_DATA_DIR=临时目录`、无 Key 启动：`/`、`/example`、`/kb`、`/health`、
      `/resume`、`/train` 均 200，首页显示「粘贴你的 API Key」引导（无 Key 降级正常）。测试进程已停，桌面 exe 已重新在 5000 运行。
      说明：从本机直连 Release 单流下载极慢（420s/6.3MB），完整 exe 下载未跑完；API digest 与同哈希 zip 已核对一致。

64. **v3.1 前端与交互刷新 · 开工（2027-01-02，分支 `feat/ui-refresh`，未发布）。**
    - 决定（作者拍板）：视觉方向「深空精致升级」、动效「中等」、只取参考库思路自己写（不引入
      xiaxia-motion 任何代码，避免版权/维护负担）、范围「主流程 + 首页 + 训练场」（知识库/历史/进度/
      开发者端跟随 tokens 不精修）。v3.0.0 的 tag/Release 不动，v3.1 单独验收后再发。
    - 参考库看完的结论：454 组独立动效/357 可交互，偏展演/拟物/音效（Canvas/WebGL/Web Audio/React 原片），
      适合当「手感词库」，不能当组件库依赖；我们只借思路（五步条、按压、数字滚动、卡片抬升、切页过渡）。
    - R1 已做（基础层 + 首页）：新增 `static/css/tokens.css`（间距/圆角/表面/文字层级/三档时长
      120/200/320ms + 缓动；reduced-motion 下归零）、`static/css/motion.css`（网格呼吸降噪、按压缩放 .985、
      `[data-reveal]` 入场 + IntersectionObserver、`@view-transition` 切页淡入、Toast、reduced-motion 兜底）、
      `static/css/home.css`（从 index 内联 style 搬出 + 五步条 + 能力卡抬升 + 686px 断点）、
      `static/js/ux.js`（入场/按压/`ZT.countUp`/`ZT.toast`，全部 try/catch + 无 JS 降级）；
      `base.html` 引入三份样式 + ux.js(defer) + `head_extra` block；`index.html` 加「主流程五步」条、
      hero/头条/能力卡 data-reveal（六张卡错峰 45ms）、内联 style 移除；`tools/shot.py` 改为内联全部
      `/static` 样式表（旧实现只内联第一个 style.css，会丢 tokens/motion）。
    - 验证：新增 `tests/unit/test_ui_refresh.py`（11 条：资源接入/顺序、首页五步条与旧契约、tokens/motion/
      ux.js 契约、无外部 URL、ux.js `node --check`、首页真实渲染、shot.py 多样式内联）；桌面 1440/1280 与
      390 手机截图在 `D:\builds\zhitu-ai\ui_r1\`（home/example/home_mobile_frame）。
    - 下一步（R2）：上传/诊断/匹配/面试/报告/优化 页面接 tokens（分数环 count-up、卡片错峰、题切换、
      report 展开过渡）；R3：训练场/示例/移动端底部操作条/可访问性（aria-live）；R4：截图回归、文档、
      版本号 3.1.0、打包发布（届时再更新 README/RELEASE 数字与 exe）。

65. **事故记录：docs/RELEASE.md 被发布后脚本误覆盖（2027-01-02，已修复）。**
    - 现象：后处理脚本 `_apply_post_release_verify.py` 末尾写错变量（把 HANDOFF 的文本 `p.write_text(t)`
      写进了 RELEASE.md），导致提交 `e451450` 起 main 上的 RELEASE.md 变成了 HANDOFF 的内容。
      Release 正文/附件、tag `v3.0.0`、HANDOFF 本身、代码与 exe 都不受影响（只是发布清单这一份文档在线上错了）。
    - 修复：`cbd898b` 从 `17f3236` 恢复 RELEASE.md 并重新补上两条本应写入的发布后记录（Release 页下载核验说明、
      18:17 发布后基线）；之后 UI 分支 rebase 到该修复之上。教训：写文档的脚本里「哪个变量代表哪个文件」必须
      逐行核对，尤其同一脚本改多份文档时（这次 `p` / `p2` / `t` 复用出了错）。

66. **前端刷新定风格：选 M1「静默深空」，首页已按方案重做（2027-01-03，分支 feat/ui-refresh）。**
    - 背景：R1 只在旧框架上换 tokens/动效，作者觉得“整体观感提升不大”。于是按“换一套视觉语言”
      出了 5 版首页静态样张（`D:\builds\zhitu-ai\ui_mocks\m1..m5`：静默深空 / 明亮纸张 / 暖黑金 /
      白底科技蓝 / 极光玻璃），作者选定 **M1 静默深空**；动效仍为中等档、只取参考库思路自己写。
    - M1 的改动（全站基础层，不只首页）：`tokens.css` 覆盖为更中性的深色（bg #08090d、
      card-solid #0f1117、描边 rgba(255,255,255,.08)、title-grad 青 #7dd3fc → 靛 #818cf8）；
      隐藏 `.zt-grid` / `.zt-stars` / `#ztField`（scene.js 仍加载但不显示，测试要求的层还在），
      `.zt-bg` 只留两层很淡的光晕；顶栏改成 1160 宽度内的细线导航（品牌字形 + 字标）、
      页脚改细线分栏、容器 padding 32px（小屏 18px）。
    - 首页（`home.css` 重写 + `index.html` hero 重写）：两栏 hero——左侧 eyebrow / h1（白字 + 青靛渐变 em）/
      lead / 副句 / CTA / 练手行 / 三枚 ✓ 信任项；右侧「简历诊断 · 样例」卡（分数环 82、硬伤清单、三条进度条，
      纯静态示意，`aria-hidden`）；五步条移到 hero 下方成横向条（5 列，小屏 2 列、`clamp(28px,8.4vw,36px)` 标题）；
      无 Key 卡改 `apikey-panel`（760px 面板）；能力卡 / 求职头条改成 M1 面板，去玻璃与霓虹阴影。
    - 验证：`test_ui_refresh` 适配后 11 条全过，全量 1069 条 OK；截图 `D:\builds\zhitu-ai\ui_r1b\`
      （home / example / home_mobile_frame 390）。
    - 下一步（R2）：上传 / 诊断 / 匹配 / 面试 / 报告 / 优化 六页按 M1 精修（顶栏/卡片/按钮已随 tokens 变；
      还要做：分数环 count-up、关键词芯片、报告卡错峰、题切换、报告展开过渡、SSE 气泡样式）；
      R3 训练场/示例/移动端底部操作条/aria-live；R4 全量截图、文档、3.1.0、打包发布。

67. **M1 主流程组件层 + 六页精修验证（2027-01-03，分支 `feat/ui-refresh`）。**
    - 在 `tokens.css` 追加「M1 组件层」（整站生效）：`.card` 平面深色面板（去 blur/上浮/发光）、
      `.btn` 去扫光去发光（主按钮青→靛渐变、`.btn.secondary` 细边）、`.btn-group` 里非 success/secondary
      的按钮退成次按钮（报告页 4 个渐变按钮 → 1 主 3 次）、表单深色输入 + 轻焦点环、页面 steps 宏去呼吸/发光、
      `.score-box/.score-ring/.score-bar` 改中性、`.err-box/.ok-box` 降饱和、`thinking-panel / report-block /
      qa-card / train-box / resume-text / reco-dir / basis` 平面化、`.answer-demo` 改青绿描边、
      报告 `.score-ring-big` 改青→靛弧且去外发光、`.reco-pos-btn.active` 降噪。
    - 视觉走查：用样例会话渲染 7 个只读页并截图（`D:\builds\zhitu-ai\ui_r2\`：p_upload / p_diagnosis /
      p_match / p_interview / p_report / p_optimize / p_resume_view），seed 脚本在
      `_ui_snap_pages.py`（不写真实数据目录）。截图确认：上传/诊断/匹配/面试/报告/优化 与首页 M1 一致。
    - 测试：`test_ui_refresh` 加 1 条 M1 组件层护栏（共 12 条），全量 1070 条 OK。
    - 备注：本轮没有改这些页面的模板结构（只动 tokens.css），所以原有 29 个读模板文本的测试不需要改；
      下一步 R3 再动模板（训练场/示例/移动端底部条/aria-live/分数 count-up 接线）。

68. **开发者端壳层对齐 M1（2027-01-03，分支 feat/ui-refresh）。**
    - 说明：开发者端本来不在 M1 精修范围内（此前只跟随 tokens）；作者问“开发者端也做了吗”时，
      用样例会话把 8 个 dev 页（/__dev、daily、pipeline、reports、intel、kb、flow、feedback）拍了一遍
      （`D:\builds\zhitu-ai\ui_dev\dev_*.png`）：卡片/按钮/输入/背景/顶栏/页脚已随 tokens 变平面，
      但 `.dev-chrome/.dev-nav` 还是旧的深蓝模糊条、`opc-mode-line` 青色发光胶囊、demo 横幅带阴影。
    - 补法（只改 tokens.css 共用壳层，不逐页重排 opc-* / kb-*）：`.dev-page .dev-chrome` 改 rgba(8,9,13,.9)
      + 细边；`.dev-tab` 颜色/active 改 #a5b4fc + #7dd3fc 下划线；`.dev-nav-sep`、`.demo-banner` 去阴影降饱和；
      `.dev-step.active` 点改青无光；`.opc-mode-line` 改细边胶囊 + 绿点无光；`.opc-entry:hover` 改薰衣草边。
    - 验证：重拍 dev_home / dev_kb，导航条与胶囊与 M1 一致；dev 页内部（opc/kb）本来就有一套去噪规则，保持。
    - 全量 1070 条测试仍全过；docs_stale 0。开发者端不需要逐页重做，若以后要也可以单独一轮。

69. **作者走查反馈修复（2027-01-03，分支 `feat/ui-refresh`）：吸顶顶栏透字 / 已选岗位不醒目 / 双按钮进度位置。**
    - ① 顶栏：M1 把 `.topbar` 覆盖成透明，但 style.css 里它是 `position: sticky`——滚动时下面文字
      透上来还重叠。改为 `rgba(8,9,13,.88)` 深底 + `blur(12px)` 细模糊 + 细边（仍吸顶、仍 M1 观感）。
    - ② 已选岗位：`jd.html` 的 `reco-choice` 做成结果条（`#recoChoice`、`✓ 已选岗位` 徽章、左强调边、
      「去分析匹配度 ↓」锚点指向 `#matchForm`），选中按钮加 ✓ 和高亮；`jd_typical` 成功后
      `_anchor="recoChoice"` 直接滚到该条；`html { scroll-behavior: smooth }`（减少动态效果时 auto）。
      原「已选：方向 · 岗位」文案保留（`test_job_reco` 锁它）。
    - ③ 异步进度面板 / 按钮文案错位：`base.html` 的提交处理器以前用 `form.querySelector(button[type=submit])`
      → 一页多个 submit（简历编辑页顶部 + 底部「保存并去诊断」）时永远取第一个：点底部按钮，面板和
      「正在启动 AI 分析…」都出现在顶部，看起来没反应（和 ② 是同一类「操作反馈不在视线内」的问题）。
      改为 `e.submitter || …` 取真正被点的按钮（同步 spinner 分支也受益）；并在面板落在视口外时
      `scrollIntoView({block:'nearest'})`（减少动态效果时直接跳）。
    - 测试：新增 `tests/unit/test_ui_feedback_fixes.py` 6 条（顶栏底色/保留 sticky、submitter、
      scrollIntoView、已选条/按钮 CSS、锚点跳转）；全量 1076 条 OK；jd 页带已选态的截图在
      `D:\builds\zhitu-ai\ui_r2\p_jd.png`。

70. **R3 交互与可访问性收尾（2027-01-03，分支 feat/ui-refresh）。**
    - 屏幕阅读器：思考流日志区 `data-role="lines"` 加 `role=status aria-live=polite`；报告页
      `.answer-demo-body` 与 `train-log` 也加同样属性 → 流式“正在写”的内容能被读出来。
    - 数字滚动：`ux.js` 自动把 `.score-ring`（诊断/匹配）与报告大环 `.ring-num` 的现有数字当目标，
      从 0 滚上去（650ms、保留小数位；非数字跳过；reduced-motion 不动），不用改模板（既有测试锁
      `class="score-ring">68<` 的写法）。
    - 入场：报告页主卡、三条动作、逐题网格加 `data-reveal`（JS 可用且未开减少动态效果时才隐藏）。
    - 手机端：`btn-group` 里的主按钮 `.success` 与首页 hero 两个 CTA 拉满宽度、居中（更好点）。
    - 测试：`test_ui_refresh` +1（共 13 条）；全量 1077 条 OK。
    - 未做（如实记）：真正吸底的移动端操作条、训练场/知识库/历史/进度/示例页的逐页精修、知识库页
      表格样式微调——这些页面目前沿用 tokens 的平面化；等作者统一走查后按反馈再动。

71. **v3.1.0 候选构建（2027-01-02 晚，分支 `feat/ui-refresh`）：M1 全量前端刷新 + 版本号。**
    - 版本：`config.APP_VERSION` 3.0.0 → **3.1.0**；README 两版 version 徽章同步 3.1.0；
      **未打 tag、未发 Release**（v3.0.0 的 tag/Release/附件保持原样，等作者统一测试后决定）。
    - exe 重打：`82,151,736` 字节（2027-01-02 21:51 重建）；桌面 `职途AI.exe` 已替换为 v3.1.0 并带
      `--dev` 运行在 5000（首页 200、/health 200、页脚 3.1.0、hero-steps 在）；新用户包
      `职途AI-用户版-v3.1.0.zip`（81,695,144 字节，含新 exe + 使用说明 v3.1.0 + 许可），旧 v3.0.0 zip 保留。
    - 本分支汇总（feat/ui-refresh 相对 main）：M1 tokens/组件层（首页两栏 hero + 样例卡 + 五步条、
      全部主流程页平面化、报告环、按钮层级）、motion.css/ux.js（入场/按压/数字滚动/轻提示/切页过渡）、
      开发者端壳层对齐、作者走查三处修复（顶栏吸底底色、已选岗位结果条、双按钮进度定位）、
      R3（aria-live、分数自动滚动、报告入场、手机主按钮全宽）。
    - 测试：全量 1077 条 OK（115 个文件）；docs_stale 0。
    - 仍待办（等作者测试反馈）：移动端吸底操作条、训练场/知识库/历史/进度/示例页逐页精修、
      README 截图按新 UI 重拍、v3.1.0 的 tag/Release/附件/校验、演示视频。

72. **作者二次走查修复（2027-01-02 晚，分支 feat/ui-refresh）：顶栏全屏+圆角、入场可重播、hover 渐显。**
    - ① 吸顶栏：之前 `.topbar` max-width 1160 且无圆角——吸顶时只在中间一段深底、边上露内容。改为外层
      `.topbar` 全屏宽度（`max-width:none`）+ `border-radius: 0 0 16px 16px` + 深底细模糊；内容包进
      新 `.topbar-inner`（`width:100%; max-width:1160px; margin:auto; padding:0 32px; height:68px`）
      与容器对齐（`base.html` 顶栏结构同步改；`test_mobile_leftovers` 锁的 style.css 移动端规则不动）。
      开发者端 `.dev-page .topbar` 覆盖成透明无圆角，避免和吸顶的 dev-chrome 叠两条横栏。
    - ② 入场重播：`ux.js` 的 reveal 之前 `io.unobserve`（只播一次）；改为 IntersectionObserver 里
      进入视口加 `.is-in`、**离开视口移除** → 每次滚下来都重新渐显（阈值 0.08、下边距 -6% 防抖）。
      并把 `data-reveal` 补到 upload/resume_view/diagnosis/match_result/interview/optimized/jd/
      train/history/progress 的顶层 `.card`（kb_admin 无顶层 card；report 已有）。
    - ③ hover：新增 `--zt-hover: 320ms`（减少动态效果归零）；`motion.css` 追加 hover 渐显层：
      卡片/QA 卡/报告块/步骤/报告动作卡/头条条目/标签/顶栏链接/kb 页签等补过渡；首页六张能力卡
      改 320ms 渐显 + 上浮 4px + 边框/底色/图标/标题颜色一起渐变（home.css 同步去旧快规则）。
    - 测试：`test_ui_feedback_fixes.py` +3 类 6 条（全屏+圆角+内层、移动内层、重播、页面标记、
      hover token/目标/降级）；全量 1083 条 OK；重拍首页 `D:\builds\zhitu-ai\ui_r5\home.png`。
    - 同时重新打了 v3.1.0 候选 exe 并覆盖桌面 exe（作者测试用）：82,151,736 字节（21:09 构建），
      桌面 `职途AI-用户版-v3.1.0.zip` → 81,695,144 字节；新 exe 已带 `--dev` 在 5000 运行
      （topbar-inner / hero-steps / motion.css 的 hover 层均确认在）。

73. **作者三次走查：hover 再放慢、渐显再放慢、所有内容块滚动渐显、更多悬浮假交互（2027-01-02 晚）。**
    - 时长：`--zt-hover` 320ms → **500ms**（链接也从 260ms 改走 --zt-hover）；新增 `--zt-reveal: 780ms`；
      减少动态效果时两者归零。
    - 渐显：入场从 transition 改为 **keyframes 只做 opacity 渐显**（780ms + `--i*60ms` 错峰），
      不再动 transform —— 之前 `.js-motion [data-reveal].is-in { transform:none }` 优先级高于
      `.feature-item:hover`，会压掉六张卡的 hover 抬升；现在 hover 抬升能真正生效。
    - 全量渐显：`ux.js` 的 `initReveal` 自动给常见内容块补 `data-reveal`（`.card / .feature-item /
      .hero-steps / .steps / .daily-news-banner / .report-action / .qa-card / .report-block / .reco-dir /
      .reco-choice / .viz-card / .train-box / .answer-demo / .score-box / .resume-text /
      .progress-timeline / .pt-node / .kb-row / .custom-panel / .opc-card / .opc-action`），
      跳过已标 / 父块已会入场的，同父级按顺序错峰；折叠里（details 未展开）的不标。
    - 更多悬浮假交互（不是按钮/链接也给反应）：hero 样例卡（上浮 3px + 边框/阴影）、五步条每格、
      信任项、viz 图、score-box、简历正文、custom-panel/basis、已选条、KB 行（上浮 2px + 边框）、
      所有 summary（缩进 3px + 变亮）、表格行、时间线节点、badge（上浮 1px + 提亮）、step 页签。
    - 测试：`test_ui_feedback_fixes` +1（共 13 条，全量 1084 条 / 115 文件）；docs_stale 0。
    - 同步重打 exe：82,151,736 字节（21:20 构建）；桌面 `职途AI-用户版-v3.1.0.zip` → 81,695,144 字节；
      桌面 exe 已替换并在 5000 带 `--dev` 运行（motion.css 的 reveal/预览卡 hover、ux.js 的
      AUTO_REVEAL 均确认由 exe 提供）。

74. **“让数据活起来”（2027-01-02 晚，作者提议，分支 feat/ui-refresh）：统一活数据层 + 用户端 + 开发者端图表。**
    - 新层（零依赖、手写）：`static/css/data-live.css` + `static/js/data-live.js`；base 引入
      （在 ux.js 之后）并在 body 顶部放共用 SVG 渐变（`#zt-grad` 等）。约定：带 `data-live` 的块里，
      `.zt-ring`（SVG 环，`--zt-p`=0~100，pathLength=100）、`.zt-bar`+`.zt-fill`（`--w`）、
      `.score-ring/.ring-num/[data-live-count]` 数字由 JS 统一接管。
    - 触发：进入视口播放（离开归零，滚回来重播；在淡入卡里的等 240ms）；**鼠标悬停 / 键盘聚焦 /
      手机点按**重播，移出保持终值；同一块 420ms 内不连播。数字 900ms easeOutCubic，条 900ms +
      70ms 错峰，环用 stroke-dashoffset 过渡。**减少动态效果 / 无 JS 时 CSS 基础态就是终值**（不隐藏）。
    - 去重：删掉 ux.js 里对 `.score-ring/.ring-num` 的自动滚分与 report.html 页内的 `.ring-num`
      滚动脚本（否则两套同时改 textContent）。
    - 用户端：首页样例卡（环 82 SVG + 数字 + 三条 bar，`data-live` 悬停重播）；诊断/匹配的
      `.score-ring` 升级为 SVG 环 + 数字（旧测试锁的 `class="score-ring">68<` 保留）+ `score-bar zt-bar`；
      匹配新增「已命中/缺失关键词」对比条（真实计数）；报告大环改 SVG + 分数条 + 逐题 SVG 条
      （`services/viz.score_strip` 的填充 rect 加 `.zt-viz-bar` 与 `--i`）+ 每张 qa 卡分数 hover 重播；
      面试加本题进度条；进度页加完成度环（`done_n`/5）；历史页加历次综合分趋势（真实记录）。
    - 开发者端：`web/opc.py` 给总览补 `latency`（今日未命中缓存的耗时桶：<2s/2–5s/5–10s/≥10s，读不到全 0）；
      `opc.html` 三张卡数字滚动 + 三张图（成功/失败条、耗时分布、复用率环；0 调用显示空态不造数）；
      `opc_intel.html` 加最近 7 天抓到/选中趋势（`weekly.days`，实际有数的天）。
    - 测试：新增 `tests/unit/test_live_data.py` 9 条；`test_ui_refresh` 改滚分断言（交 data-live）；
      全量 1094 条 / 116 文件；docs_stale 0。截图 `D:\builds\zhitu-ai\ui_r7\`（v_home / v_diagnosis /
      v_match / v_report / v_progress / v_dev / v_intel）。
    - 同步重打 exe：82,151,736 字节（21:51 构建）；桌面 `职途AI-用户版-v3.1.0.zip` → 81,695,144 字节；
      桌面 exe 已替换并在 5000 带 `--dev` 运行（data-live.js / data-live.css / 首页 data-live /
      `/__dev` 图表均确认由 exe 提供）。
    - 未做（如实记）：报告四段分析 SVG（followup/健康卡）内部条未逐个动画；优化页文本统计与训练场统计；
      开发者端工单/流水线页的节点逐个点亮（流水线本就是 SVG 图，现只随滚动淡入）。

### 4.5 反馈闭环（这一周新增的一条完整回路）

产品页页脚 → `/feedback` 提报 → 控制台「用户反馈」→「分析反馈」让模型判轻重 →
手动「写进工单」（或判为阻塞的自动进）→「每日工单」→「交给 AI」生成任务书 → 改完标「已修复」
→ 重跑，条目从工单里消失。

几个定死的口径，改代码前先读：

1. **提交时不定性**：表单没有严重程度；判定只发生在「分析反馈」。
2. **分析是手动的**，不进流水线：自查阶段必须只读、确定性、不调模型。
3. **建议没有自动出口**：判为「做」也不自动进工单，进不进由人决定（`verdict` 是判断，排单是决定）。
4. **只有「已判阻塞且未结案」的 bug 自动进工单**；其余靠「写进工单」。
5. **分析失败保留旧判定**，不退回规则兜底，也不清空。
6. **来源要区分**：开发者自己提的标 `source=dev`，否则"有多少真实用户提过意见"会失真。
7. **该进单但没进单时页面必须说**（排队/新判阻塞都算），并给「重新生成工单」按钮。
8. 反馈落盘在 `%USERPROFILE%\.zhitu_ai\feedback\`，一条一个 JSON；**命中隐私整条拒绝**，不静默清洗。

排查入口：`/__dev/feedback` 看队列与结论、`/__dev/daily` 看待办与任务书、
`opc_reports/suggestions_YYYYMMDD.md` 看评估报告原文。

## 五、隐私与合规红线（发布前逐条核对）

- 简历 / JD / 面试作答**只发给用户自己配置的模型**（`SILICONFLOW_BASE_URL` 可指向自建端点）；
- **不落盘**（例外仅四处，且都在文档里写明）：输入只在**进程内存**里，上传文件直接在内存解析、**不写临时文件**；磁盘上只允许存在 ① API Key（`%USERPROFILE%\.zhitu_ai\config.json`，可含手工写入的 provider/base_url/model）、② 用户自己改过的 `knowledge_base/*.json`、③ **用户显式勾选的面试复盘**（`%USERPROFILE%\.zhitu_ai\history.json`，默认不写，最多 20 条，只存题目/作答/评分点评/截断后的岗位标识，**不含简历正文**，可逐条或一键删除）、④ **分数轨迹**（`%USERPROFILE%\.zhitu_ai\trail.json`，诊断/面试成功后自动追加，只存分数/时间/类型/可选岗位名（诊断时为空），**不含简历正文、题目或作答**，最多 500 个点，可单独清空）；
- **复盘默认关**：`/interview/history/save` 必须收到 `enabled=1` 才写盘，未勾选时明确提示“本次没有写入任何记录”；
- **不接第三方**：没有遥测、没有账号、没有错误上报、没有 CDN；页面与静态资源全部本地；
- **只监听 `127.0.0.1` 且无鉴权**：这是单机单用户前提，不是部署偏好，不要用公网反向代理暴露；
- 页面全程展示「AI 生成内容仅供参考，请人工复核」；
- **试点 / 评测数据（如有）只在本机生成、本机导出**，不随应用上传，也不进入任何自动写入路径；
- 已入库文件里**不允许出现任何 `sk-` 开头的 Key**（发布前跑 `git grep -n -I -E "sk-[0-9A-Za-z]{20,}"`，应为 0 命中）。

## 六、已实现功能（按版本）

| 版本 | 内容 |
|---|---|
| v2.0 | 5 步主流程（上传 → 诊断 → 匹配 → 面试 → 优化）、本地优先合规表述 |
| v2.1 | 首页求职头条轮播、`/progress` 进度时间线、示例一键速填、`/kb` 知识库可视化、深空主题 |
| v3.0 | 异步“打字机”思考流（`/api/analyze` 轮询）、**自适应多轮追问（快速 1 轮 / 深度最多 5 轮，提前收尾）**、报告看板、Word/PDF 导出、可编辑知识库 |
| v3.1 | 面试可复盘（默认关、仅本机、最多 20 条、可一键删除）、范文按需生成（报告 41s→10s 级）、DeepSeek 官网支持 |
| 架构重构 1–8（2026-11-01，未发版） | 面试状态机下沉 `services/interview_flow`；45+ 路由拆进 `web/` 包；新增 `store/`（路径/原子写/复盘/轨迹）；训练场 `/train`；题库打底出题 + 校验；报告三条规则动作；会话级判定型缓存（二次运行命中）；README / ARCHITECTURE / HANDOFF / RELEASE 重写；测试 31 文件 / 463 条 |

> 版本号目前仍是 `3.0.0`；是否把架构重构单独发成 v3.2，由 `docs/RELEASE.md` 的发布决策定。

## 七、下一步候选（按价值排序）

0. ~~反馈闭环~~（已完成：提报 → 分诊 → 排单 → 任务书 → 修复 → 归零）
1. **补一张“面试追问”的演示 GIF / 录屏**：现有 6 张静态截图可用，但“追问五层”是核心卖点，动图比文字有说服力。
2. **前端流式接线的收尾修复**：后端 SSE 接口都在；按第 4.3 节第 12 条重做跳转时机，再决定是否替换同步 + 打字机。
3. **首次运行引导**：没 Key 时首页只有输入框，可加一句“3 步拿到 Key”的说明，降低劝退率。
4. **导出 PDF 的字体自检**：启动时探测中文字体，缺字体在导出页给出人话提示，而不是输出方块。
5. **移动端面试练习视图**：逐题对话页在窄屏下的输入与追问切换还可以更顺手。
6. **更多可切换的模型服务商**：现在 `config.resolve_provider()` 已支持 5 家内置 + 自定义平台（硅基流动 / DeepSeek 官网 / 智谱 GLM / Kimi / 通义千问 / 其它平台）；新增一家主要改 `PROVIDER_DEFAULTS` / `provider_info` / `PROVIDER_CHOICES`。

> 已完成、不要再当待办：首页 6 张截图重拍、面试历史本地留存、训练场、题库出题管线、报告三条动作、会话级缓存、分数轨迹。

## 八、发布怎么发（详细清单见 `docs/RELEASE.md`）

1. 改 `config.APP_VERSION` → 跑 `python -m unittest discover -s tests\unit -t .`（**116 个文件 / 1094 条必须全过**）
2. 重新打包，产物直接放 `D:\builds\zhitu-ai\dist\`
3. 走一遍 `docs/RELEASE.md` 的清单（架构图 / README / 截图 / 隐私表述 / 许可证 / 第三方声明 / 试点数据 / 演示视频）
4. `git tag v3.0.0` + GitHub Release 上传 exe（tag 仍未打，保持未勾）

## 九、关键文件

```
D:\我的项目\zhitu-ai\
  app.py             Flask 入口、依赖注入装配、内存会话与锁、context_processor、端口自检
  web/               11 个文件：__init__ / home / resume / flow / interview / feedback / report / trainer / system / common / opc
  routes_analyze.py  异步思考流：POST /api/analyze + 轮询 GET + 后台 handler
  config.py          环境变量 + 服务商解析 + APP_VERSION（版本唯一来源）
  llm.py             模型调用封装：超时 / 重试 / 错误归一化 / JSON 兜底 / 流式
  thinking.py        异步任务状态机 + 看门狗（MAX_TASK_SECONDS 按 LLM 预算推导，当前 600）
  resume_parser.py   PDF/DOCX/TXT → 文本 → 清洗 → 体积上限（内存解析）
  kb.py              知识库注入提示词
  store/             本机 JSON 存储层：paths / jsonfile / history（面试复盘）/ trail（分数轨迹）
  services/          40 个文件（清单与职责见 docs/ARCHITECTURE.md 4.3）
  sitecustomize.py   盘根 Python 的 site-packages 补丁
  tools/workplan.py  每日工单生成器（仓库驱动，零网络零模型）
  tools/shot.py      HTML 快照 → PNG（Edge 无头，内联 CSS 后离线渲染）
  tests/real_e2e.py  真实全流程验收脚本（会花 token；带 --snapshots 出快照）
  templates/         Jinja2 页面（base.html 里有步骤条与合规横幅）
  docs/              ARCHITECTURE.md（分层与逐文件职责）、HANDOFF.md（本文）、RELEASE.md、screenshots/
  tests/unit/        116 个测试文件 / 1094 条用例（以 `python -m unittest discover -s tests/unit -t .` 输出为准）
```

## 十、怎么继续

新会话开场只需要一句：

> 读 `docs/HANDOFF.md` 和 `docs/ARCHITECTURE.md`，然后按第七节第 1 项继续（补面试追问的演示 GIF）。

所有状态都在仓库和本文档里，不依赖对话记忆。
