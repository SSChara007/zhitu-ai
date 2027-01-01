# 发布清单 · 职途 AI v3.0.0

> 每次发版照着从上往下打勾。任一项没勾，就不要打 tag。
> 最后更新：2027-01-01（Claude Code 评审后的审核修复基线）

## 一、版本与代码

- [x] `config.py` 的 `APP_VERSION` 已改成本次版本号（页脚、README 徽章同步）——当前 `3.0.0`
- [ ] 工作区干净：`git status --porcelain` 无输出——**本次文档重构尚未提交**，提交前此项不能勾
- [x] 提交按功能分批，提交信息写清“改了什么、为什么”（重构 1–8 已按步骤拆分）
- [ ] `git tag v3.0.0`（tag 打在最终发布提交上，不打在中间态）

## 二、测试

- [x] 单元测试全过：`python -m unittest discover -s tests\unit -t .` → **1013 tests OK**
- [x] 用例数量没有比上一版减少（当前基线：**108 个文件 / 1013 条**）
- [ ] 手工走一遍主流程：上传 → 诊断 → 匹配 → 面试 → 评估 → 优化 → 导出（需真 Key，决赛前做一次并记录）
- [x] 没配 Key 时的降级路径正常（首页提示设置 Key，不白屏不报错）——实测：无 Key 启动，`/`、`/resume`、`/kb`、`/progress`、`/train` 全部 200，首页出现“设置 API Key”提示

## 三、架构与文档

- [x] `docs/ARCHITECTURE.md` 已建立：开头 mermaid 分层图、分层规则、`POST /interview/answer` 完整链路、逐文件职责表、数据落盘白名单、四条红线
- [x] mermaid 语法可渲染：` ```mermaid ` 到 ` ``` ` 闭合，首行为 `graph TD`（GitHub 渲染）
- [x] 文档内所有文件路径真实存在（已用 `git ls-files` / `ls` 核对）
- [x] 文档里的数字与实测一致：`1013 tests`、108 个 unit 文件、exe **82,051,193 字节（≈78 MiB）**
- [x] 文档中不再出现已删除的旧路由文件，也不再出现旧的单轮追问表述
- [ ] `.gitignore` 的 `docs/*` 白名单已加入 `docs/ARCHITECTURE.md`（当前尚未加入，提交前必须补 `!docs/ARCHITECTURE.md`）

## 四、README 与截图

- [x] `README.md` 按新结构重写：三张能力标签（追问五层 / 数据边界 / 简历到复盘闭环）→ What it does → How it's built → Design decisions → Quick start / Configuration / Tests
- [x] `README.zh-CN.md` 同步重写，不是逐句翻译：先讲“凭什么不一样”，再讲功能、架构、决策、数据边界
- [x] 中英双版都引用了 `docs/ARCHITECTURE.md`，并给出同一张分层图 / 缩略图
- [x] 测试数两版均已改成 **108 files / 1013 tests**
- [x] 两版隐私表述一致且与代码一致：上传文件内存解析；落盘四类白名单；复盘默认关；`history.json` / `trail.json` 均不含简历正文；用户数据唯一出站是用户配置的模型，开发者端额外抓取公开求职/职场 RSS（不携带用户数据、仅 `--dev`）
- [x] 6 张截图与当前界面一致（`docs/screenshots/`，被 README 引用）——2026-11-01 两轮重拍：加宽布局（1160）与背景互动层生效，渲染参数 `--size 1280,800 --scale 2`（首页 `1280,1000`）
- [ ] 快速开始能照着走通（`pip install -r requirements.txt` → `python app.py`）——需在干净环境复跑一次
- [x] 打包命令与产物大小描述准确（exe ≈ 78 MB，实测 **82,051,193 字节**，2027-01-01 构建）

## 五、打包

- [x] 从**干净工作区**打包：`python -m PyInstaller --noconfirm 职途AI.spec`（本次 exe 于文档改动前、代码 HEAD 一致时构建）
- [x] 产物放 `D:\builds\zhitu-ai\dist\`，**不要**留在源码目录
- [x] 新 exe 双击可启动、自动开浏览器、首页能填 Key（实测 `GET /` 200、`GET /kb` 200、页脚 v3.0.0）
- [x] 旧 `build\` 先清掉再打（用 `--clean`，产物落在 D:\builds）

## 六、合规与许可

- [x] 入库文件扫描不到 API Key：`git grep -n -I -E "sk-[0-9A-Za-z]{20,}"` 无输出
- [ ] `LICENSE`（MIT）、`THIRD_PARTY_NOTICES.md`、`licenses/` 齐全且与依赖版本对得上（文件齐，版本待核）
- [x] 隐私表述复核：本地优先但**非离线**；简历/JD/作答正文会发给所配模型且**未脱敏**；输入只在内存；落盘仅四类白名单；无账号、无遥测
- [x] 页面“AI 生成内容仅供参考，请人工复核”仍在
- [ ] 示例数据（`examples/`）不含任何真实个人信息
- [ ] 试点数据只在本机生成、本机导出，未进入仓库、未上传（试点开始后补此勾）

## 七、发布

- [ ] `git tag v3.0.0`（当前仍未打）
- [ ] GitHub Release 标题 `v3.0.0`，正文写“改了什么 / 升级注意 / 已知问题”
- [ ] 上传 `职途AI.exe`，并注明校验方式（文件大小或 SHA256）
- [ ] Release 正文贴快速开始三行命令，不要求用户读完整 README
- [ ] 演示视频已录制并放到 Release / README（当前未完成）
- [ ] 试点数据已完成本机导出与脱敏复核（当前未完成）
- [ ] 发完在本文件打勾，并把新基线（版本、用例数、exe 大小）记到 `docs/HANDOFF.md` 第二节

## 八、发布后 24 小时

- [ ] 自己从 Release 页下载一次 exe 试跑（确认上传的包和本地一致）
- [ ] 记录首日反馈到 `docs/HANDOFF.md` 的“下一步候选”
- [ ] 若有紧急问题，回滚方式是 `git revert` + 重新打包，不回滚已发布 tag
