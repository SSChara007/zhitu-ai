# 交接文档 · 职途 AI（zhitu-ai）现状（2026-10-31）

> 用途：新会话 / 换人接手时**先读这一份**，避免重复踩坑。以下结论都是在本机实测过的，不是推测。

## 一、这是什么

本地单用户的求职助手（Flask + 内存会话，跑在 `127.0.0.1:5000`，端口被占会自动往后找）：

上传简历 → AI 结构化解析 → 简历诊断（评分 + 逐条硬伤）→ 粘贴 JD → 岗位匹配（缺失关键词）
→ 模拟面试（5–8 题，每题一次 AI 追问）→ 评估报告 → 一键优化 → 导出 Word/PDF。

**不是离线应用**：简历、JD、面试作答的正文会明文发给你配置的模型（默认硅基流动 DeepSeek-V3）。

## 二、当前状态（2026-10-31）

| 项 | 值 |
|---|---|
| 代码 | `D:\我的项目\zhitu-ai`，HEAD `9cab59c`，工作区干净 |
| 版本 | `3.0.0`（唯一来源 `config.APP_VERSION`，页脚展示） |
| 测试 | 11 个 unit 文件 / **138 条用例全过**（1.2 秒，全部 mock，不需要 API Key） |
| 模型 | **DeepSeek 官网**（`deepseek-flash`，Key 在机器环境变量 `DEEPSEEK_API_KEY`）；硅基流动作为备选仍可用 |
| 应用 | `python app.py` 可启动，实测 `GET /` 200、`GET /kb` 200 |
| 打包产物 | 已移出源码目录，见 `D:\builds\zhitu-ai\`（exe 76MB / 2026-10-31 重打、旧版留 `_旧_职途AI_20261021.exe`、zip 161MB、build 99MB） |
| 仓库体量 | 源码 4.1MB（不含 `__pycache__`；含缓存约 9MB）；接手前只有 2 次提交（`a4b8bc1` → `35cc036`），现已按功能拆分提交 |
| 每日工单 | `python tools\workplan.py` → `opc_reports\workplan_YYYYMMDD.md`（仓库驱动，零网络零模型） |
| 依赖 | flask / pdfplumber / python-docx / reportlab / openai / pillow（见 `requirements.txt`） |

## 三、常用命令

```powershell
# 跑全量单元测试（必须有 OK 才提交）
cd D:\我的项目\zhitu-ai
python -m unittest discover -s tests\unit -t .

# 启动（源码方式）
python app.py
# 打包（产物在 dist\，注意先确认已清空旧 build\）
python -m PyInstaller --noconfirm 职途AI.spec

# 每日工单：把仓库真实状态变成"带落点文件 + 验收方式"的待办
python tools\workplan.py            # 写 opc_reports\workplan_YYYYMMDD.md
python tools\workplan.py --print    # 只看不写
python tools\workplan.py --no-tests # 跳过跑测试

# 真实全流程验收（会花 token，约 14 次模型调用）
python tests\real_e2e.py                 # 6 题全跑
python tests\real_e2e.py --questions 2   # 只答 2 题，省 token
python tests\real_e2e.py --snapshots D:\tmp\shots   # 顺便存页面快照
python tools\shot.py D:\tmp\shots\png D:\tmp\shots\*.html   # 快照 → PNG 截图

# 提交（按功能分批，别一次一个提交塞完）
git add -A; git commit -m "fix: ..."
```

`tests\` 下的 `e2e_*.py` / `real_e2e.py` / `launch_smoke.py` 要真 Key、会消耗 token，**不要**放进提交前的必跑项。

## 四、必须知道的坑（都踩过）

1. **Python 装在盘根 `D:\python.exe`**：`sys.prefix` 会算成 `D:`（缺反斜杠），site-packages 变成驱动器相对路径 `D:Lib\site-packages`。只要当前目录在 D 盘，`python app.py` 就报 `ModuleNotFoundError: No module named 'flask'`。
   已在项目根目录加 `sitecustomize.py` 自动补绝对路径（正常安装的 Python 上是空操作）。**根治办法**：把 Python 装进普通目录（`D:\Python314`）。
2. **`.gitignore` 里 `docs/*` 只放行 `screenshots/`**：往 `docs/` 放文档前必须先在忽略规则里加白名单，否则文件被静默忽略、commit 里根本不会出现（`HANDOFF.md`/`RELEASE.md` 已加白）。
3. **打包产物不要留在源码目录**：`dist/`、`build/`、`*.zip` 合计 330MB，占整个目录 97%。统一放 `D:\builds\zhitu-ai\`。
4. **PDF 中文靠系统字体**：reportlab 找不到宋体/雅黑（Linux 上 Droid/Noto）就退回 Helvetica，中文变方块。打包 exe 不解决这个，取决于目标机器字体。
5. **别用推理模型**：硅基流动的 V3.2 / R1、DeepSeek 官网的 `deepseek-v4-pro` 都带思考链，单步 40–100 秒，会直接冲垮交互。当前默认：官网 `deepseek-flash`、硅基 `deepseek-ai/DeepSeek-V3`（`config.PROVIDER_DEFAULTS`）。
5.1 **流式（SSE）后端已就绪、前端接线回收了**：`llm.chat_stream()` + 三个 `/stream` 接口都实测可用（首块 2.8–3.7s，整段 3.0–5.7s，状态也能落库），但前端在真浏览器里没跑通"流结束后切换状态"——气泡能长出来，页面不跳。已回滚成同步 + 打字机。**重做时先解决这一点**：不要依赖 `done` 事件做跳转，改成"收到最后一块后起 500ms 空闲定时器再跳"，或让服务端最后一个事件里直接带跳转地址。
6. **不要用字符串替换改代码**：路由与模板里有大量同名片段，替换容易静默改错位置。按行定位、改完立刻跑测试。
7. **测试必须走 `-m unittest discover`**：以前 README 写的是 `for f in tests/unit/*.py` 逐个跑，在盘根 Python 环境里会集体失败、看起来像"测试全挂"。
8. **`subprocess(text=True)` 在中文 Windows 上按 GBK 解码**，而 git / unittest 输出是 UTF-8，直接抛 `UnicodeDecodeError`（后台线程崩、结果静默变空）。`tools/workplan.py` 里统一走 `_run()` 强制 `encoding="utf-8", errors="replace"`，新写的脚本别绕开它。
9. **旧的 OPC 流水线（抓 RSS 的 4 个 Agent 版）不在仓库里**：2026-10 开源清理时按 `.gitignore` 的"内部文件"规则排除，从未进过 git。原始代码只在 `zhitu-ai.zip` 备份里，已解包到 `D:\builds\zhitu-ai\_recovered\`；新版仓库驱动工单是 `tools/workplan.py`，不要指望 `opc_pipeline.py`。
10. **换模型服务商要重调 `max_tokens`**：DeepSeek 官网 `deepseek-flash` 在 `max_tokens=700` 时对"诊断/匹配"这类长 JSON 提示词**直接返回空串**（不报错），表现为"AI 结果解析失败"或页面静默跳回上一步。已把 diagnosis/matching 提到 1800、面试出题 1600、**评估报告 2600**；`llm.chat()` 另有兜底：空响应或 JSON 结尾不完整时自动把预算翻倍（最多 4000）重试一次。
11. **评估报告曾经是最慢的一步（41 秒），已治**：原因是提示词要求 6 题各给 200 字范文，一次吐 2000+ token。现在范文改成「点开再生成」（`POST /report/answer/<qid>`，结果缓存在会话），报告降到 **10.2 秒**，点开单题 5.3 秒。改这条链路时注意：`EVAL_PROMPT` 里已经明确要求**不要**输出 model_answer，别又加回去。

## 五、隐私与合规红线（发布前逐条核对）

- 简历 / JD / 面试作答**只发给用户自己配置的模型**（`SILICONFLOW_BASE_URL` 可指向自建端点）；
- **不落盘**（例外仅四处，且都在文档里写明）：输入只在内存与处理后立即删除的临时文件里；磁盘上只允许存在 ① API Key（`%USERPROFILE%\.zhitu_ai\config.json`）、② 用户自己改过的 `knowledge_base/*.json`、③ **用户显式勾选的面试复盘**（`%USERPROFILE%\.zhitu_ai\history.json`，默认不写，最多 20 条，只存题目/作答/评分，不含简历正文，可一键删除）、④ **分数轨迹**（`%USERPROFILE%\.zhitu_ai\trail.json`，诊断/面试成功后自动追加，只存分数/时间/岗位名，不含简历正文，最多 500 个点，可单独清空）；
- **复盘默认关**：`/interview/history/save` 必须收到 `enabled=1` 才写盘，未勾选时明确提示"本次没有写入任何记录"；
- **不接第三方**：没有遥测、没有账号、没有错误上报；
- 页面全程展示「AI 生成内容仅供参考，请人工复核」；
- 已入库文件里**不允许出现任何 `sk-` 开头的 Key**（实测扫描为 0 命中，发布前再扫一次）。

## 六、已实现功能（按版本）

| 版本 | 内容 |
|---|---|
| v2.0 | 5 步主流程（上传 → 诊断 → 匹配 → 面试 → 优化）、本地优先合规表述 |
| v2.1 | 首页求职头条轮播、`/progress` 进度时间线、示例一键速填、`/kb` 知识库可视化、深空主题 |
| v3.0 | 异步"打字机"思考流（`/api/analyze` 轮询）、面试每题一次 AI 追问（防死循环）、报告看板、Word/PDF 导出、可编辑知识库 |
| v3.1 | **面试可复盘**（默认关、仅本机、最多 20 条、可一键删除）、范文按需生成（报告 41s→10s）、DeepSeek 官网支持 |

## 七、下一步候选（按价值排序）

1. ~~**重拍首页截图（合规相关，发布前必须做）**~~ **已完成（2026-11-01 二轮）**：6 张截图已按新界面全部重拍——合规横幅、加宽布局（1160）、背景互动层都已生效；渲染改为 1280 视口 ×2 缩放，内容铺满画幅，不再是"中间一条、四周空白"。重拍命令见 `docs/RELEASE.md`。
2. **补一张真实截图/录屏 GIF**：现有 6 张截图可用，缺"面试追问"的动图，README 的卖点靠它说服人。
3. **首次运行引导**：没 Key 时首页只有输入框，可加一句"3 步拿到 Key"的说明，降低劝退率。
4. **导出 PDF 的字体自检**：启动时探测中文字体，缺字体在导出页给出人话提示，而不是输出方块。
5. **面试历史本地留存（可选项，默认关）**：目前一关页面就没了，想复盘的意愿很强，但要用户显式开启才落盘。

## 八、发布怎么发（详细清单见 `docs/RELEASE.md`）

1. 改 `config.APP_VERSION` → 跑 `python -m unittest discover -s tests\unit -t .`（93 条必须全过）
2. 重新打包，产物直接放 `D:\builds\zhitu-ai\dist\`
3. 走一遍 `docs/RELEASE.md` 的清单（截图 / 隐私表述 / 许可证 / 第三方声明）
4. `git tag v3.0.0` + GitHub Release 上传 exe

## 九、关键文件

```
D:\我的项目\zhitu-ai\
  app.py             Flask 入口、依赖注入装配、内存会话、context_processor、端口自检
  web/               按流程拆分的路由：home/resume/flow/interview/report/system
  routes_analyze.py  异步思考流：POST /api/analyze + 轮询 GET
  config.py          环境变量 + APP_VERSION（版本唯一来源）
  llm.py             模型调用封装：超时 / 重试 / 错误归一化 / JSON 兜底
  thinking.py        异步任务状态机 + 看门狗（MAX_TASK_SECONDS=300）
  resume_parser.py   PDF/DOCX → 文本 → 清洗 → 体积上限
  kb.py              知识库注入提示词
  store/             本机 JSON 存储层：paths / jsonfile / history（面试复盘）/ trail（分数轨迹）
  services/          extract / diagnosis / matching / interview / optimize / build_resume / export / kb_admin / cache_util
  sitecustomize.py   盘根 Python 的 site-packages 补丁
  tools/workplan.py  每日工单生成器（仓库驱动，零网络零模型）
  tools/shot.py      HTML 快照 → PNG（Edge 无头，内联 CSS 后离线渲染）
  tests/real_e2e.py  真实全流程验收脚本（会花 token；带 --snapshots 出快照）
  templates/         Jinja2 页面（base.html 里有步骤条与合规横幅）
  docs/              HANDOFF.md（本文）、RELEASE.md、screenshots/
  tests/unit/        11 个测试文件 / 128 条用例
```

## 十、怎么继续

新会话开场只需要一句：

> 读 `docs/HANDOFF.md`，然后按第七节第 1 项继续（补面试追问的动图）。

所有状态都在仓库和本文档里，不依赖对话记忆。
