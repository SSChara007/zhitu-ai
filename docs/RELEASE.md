# 发布清单 · 职途 AI v3.0.0

> 每次发版照着从上往下打勾。任一项没勾，就不要打 tag。
> 最后更新：2027-01-02（发布收尾：requirements.lock + 干净环境复跑 + 真 Key 主流程 + 评审归档）

## 一、版本与代码

- [x] `config.py` 的 `APP_VERSION` 已改成本次版本号（页脚、README 徽章同步）——当前 `3.0.0`
- [x] 工作区干净：`git status --porcelain` 无输出（发版前再确认一次）
- [x] 提交按功能分批，提交信息写清“改了什么、为什么”（重构 1–8 已按步骤拆分）
- [ ] `git tag v3.0.0`（tag 打在最终发布提交上，不打在中间态）

## 二、测试

- [x] 单元测试全过：`python -m unittest discover -s tests\unit -t .` → **1058 tests OK**
- [x] 用例数量没有比上一版减少（当前基线：**113 个文件 / 1058 条**）
- [x] 手工走一遍主流程：上传 → 诊断 → 匹配 → 面试 → 评估 → 优化 → 导出（需真 Key，决赛前做一次并记录）——2027-01-02 实跑：DeepSeek 真 Key、临时数据目录、examples 虚构样例，10 步全过（抽取 3.9s / 诊断 7.8s / 匹配 4.7s / 出题 3.2s / 评估 5.2s / 优化 26.1s / 导出 Word 37,142B 与 36,867B）；记录见 HANDOFF 第 61 条
- [x] 没配 Key 时的降级路径正常（首页提示设置 Key，不白屏不报错）——实测：无 Key 启动，`/`、`/resume`、`/kb`、`/progress`、`/train` 全部 200，首页出现“设置 API Key”提示

## 三、架构与文档

- [x] `docs/ARCHITECTURE.md` 已建立：开头 mermaid 分层图、分层规则、`POST /interview/answer` 完整链路、逐文件职责表、数据落盘白名单、四条红线
- [x] mermaid 语法可渲染：` ```mermaid ` 到 ` ``` ` 闭合，首行为 `graph TD`（GitHub 渲染）
- [x] 文档内所有文件路径真实存在（已用 `git ls-files` / `ls` 核对）
- [x] 文档里的数字与实测一致：`1058 tests`、113 个 unit 文件、exe **82,098,331 字节（≈78 MiB）**
- [x] 文档中不再出现已删除的旧路由文件，也不再出现旧的单轮追问表述
- [x] `.gitignore` 的 `docs/*` 白名单已加入 `docs/ARCHITECTURE.md`（`!docs/ARCHITECTURE.md`）

## 四、README 与截图

- [x] `README.md` 按新结构重写：三张能力标签（追问五层 / 数据边界 / 简历到复盘闭环）→ What it does → How it's built → Design decisions → Quick start / Configuration / Tests
- [x] `README.zh-CN.md` 同步重写，不是逐句翻译：先讲“凭什么不一样”，再讲功能、架构、决策、数据边界
- [x] 中英双版都引用了 `docs/ARCHITECTURE.md`，并给出同一张分层图 / 缩略图
- [x] 测试数两版均已改成 **113 files / 1058 tests**
- [x] 两版隐私表述一致且与代码一致：上传文件内存解析；落盘四类白名单；复盘默认关；`history.json` / `trail.json` 均不含简历正文；用户数据唯一出站是用户配置的模型，开发者端额外抓取公开求职/职场 RSS（不携带用户数据、仅 `--dev`）
- [x] 6 张截图与当前界面一致（`docs/screenshots/`，被 README 引用）——2026-11-01 两轮重拍：加宽布局（1160）与背景互动层生效，渲染参数 `--size 1280,800 --scale 2`（首页 `1280,1000`）
- [x] 快速开始能照着走通（`pip install -r requirements.txt` → `python app.py`）——2027-01-02 两个全新 venv 实跑：① requirements.txt（解析到更新的版本）② requirements.lock（exe 同版本）；`python app.py` 启动后 `/`、`/kb` 均 200；两套环境 1058 条测试全过（记录见 HANDOFF 第 61 条）
- [x] 打包命令与产物大小描述准确（exe ≈ 78 MB，实测 **82,098,331 字节**，2027-01-02 构建）

## 五、打包

- [x] 从**干净工作区**打包：`python -m PyInstaller --noconfirm 职途AI.spec`（本次 exe 于文档改动前、代码 HEAD 一致时构建）
- [x] 产物放 `D:\builds\zhitu-ai\dist\`，**不要**留在源码目录
- [x] 新 exe 双击可启动、自动开浏览器、首页能填 Key（实测 `GET /` 200、`GET /kb` 200、页脚 v3.0.0）
- [x] 旧 `build\` 先清掉再打（用 `--clean`，产物落在 D:\builds）

## 六、合规与许可

- [x] 入库文件扫描不到 API Key：`git grep -n -I -E "sk-[0-9A-Za-z]{20,}"` 无输出
- [x] `LICENSE`（MIT）、`THIRD_PARTY_NOTICES.md`、`licenses/` 齐全且与依赖版本对得上——2027-01-02 核对：THIRD_PARTY_NOTICES.md 第 1 节 33 个运行时组件与本机构建环境（Flask 3.1.3 / openai 3.13.0 / pdfplumber 0.11.10 / python-docx 1.2.0 / reportlab 5.0.1 / pillow 12.3.0 等）逐一相符；新增 `requirements.lock` 锁定同一套版本，`licenses/` 33 个目录与第 1 节组件对应（2027-01-02 核对时发现并补齐了缺失的 `pypdfium2-5.13.0`）
- [x] 隐私表述复核：本地优先但**非离线**；简历/JD/作答正文会发给所配模型且**未脱敏**；输入只在内存；落盘仅四类白名单；无账号、无遥测
- [x] 页面“AI 生成内容仅供参考，请人工复核”仍在
- [x] 示例数据（`examples/`）不含任何真实个人信息——2027-01-02 复核：全部为虚构样例（李四 / 139-0000-5678 / lisi@example.com）
- [ ] 试点数据只在本机生成、本机导出，未进入仓库、未上传（试点开始后补此勾）——尚未开始试点

## 七、发布

- [x] `git tag v3.0.0` —— 2027-01-02 打在 `b26953a`（最终发布提交），已推到 origin
- [x] GitHub Release 标题 `v3.0.0`（显示名 `职途 AI v3.0.0`），正文写“改了什么 / 升级注意 / 已知问题 / 快速开始 / 附件校验” —— 已发布：https://github.com/SSChara007/zhitu-ai/releases/tag/v3.0.0 （2027-01-02）
- [x] 上传 exe 并注明校验方式 —— 附件：`zhitu-ai-v3.0.0.exe`（82,098,331 字节 / SHA256 `493ABF…6D57EE`）、`zhitu-ai-v3.0.0-windows.zip`（81,642,680 字节 / SHA256 `0FBAFC…3F6F`，含 exe + 使用说明 + 示例 + 许可）、`THIRD_PARTY_LICENSES-v3.0.0.zip`（119,606 字节 / SHA256 `C77765…040D`）。GitHub 的附件名不支持中文，所以用 ASCII 名；exe 内容与 `职途AI.exe` 完全一致（SHA256 相同），zip 里的可执行文件仍叫「职途AI.exe」
- [x] Release 正文贴了快速开始三行命令（下载运行 → 首页填 Key → 上传简历开始），不需要读完整 README
- [ ] 演示视频已录制并放到 Release / README（当前未完成）
- [ ] 试点数据已完成本机导出与脱敏复核（当前未完成）
- [x] 发完在本文件打勾，并把新基线（版本、用例数、exe 大小）记到 `docs/HANDOFF.md` 第二节 —— 2027-01-02 已记（状态表 + 第 62 条）

## 八、发布后 24 小时

- [ ] 自己从 Release 页下载一次 exe 试跑（确认上传的包和本地一致）——2027-01-02 已完成：GitHub API 的 asset digest 与本地 exe 的 SHA256 一致（`493ABF…6D57EE`）；把 `zhitu-ai-v3.0.0-windows.zip`（与 Release 附件同 SHA256 `0FBAFC…3F6F`）解压到干净目录，确认含 使用说明.txt / 示例文件 / LICENSE / THIRD_PARTY_NOTICES.md / licenses（33 个目录），包内 `职途AI.exe` 哈希与 Release 的 exe 一致；用该 exe 以临时 `ZT_DATA_DIR` + 无 Key 模式启动：`/`、`/example`、`/kb`、`/health`、`/resume`、`/train` 均 200，首页显示填 Key 引导。从本机直连 Release 单流下载极慢（420 秒仅 6.3MB，环境网络原因），完整 exe 下载未在本次跑完；另用 API digest/同哈希包核对，等价于收到同一二进制
- [ ] 记录首日反馈到 `docs/HANDOFF.md` 的“下一步候选”
- [ ] 若有紧急问题，回滚方式是 `git revert` + 重新打包，不回滚已发布 tag

## 九、2027-01-02 发布收尾记录（冻结代码 HEAD `d45bc63` 期间）

- exe SHA256 `493ABF463F93A7D1ECE230C3DBC2546E5C80E4E5DE138358161A8B661E6D57EE`（82,098,331 字节；dist 与桌面 exe 一致，由 02:00 的同一份代码 HEAD 构建）。
- 冻结：不再改功能与结构；本轮只新增/更新发布材料（`requirements.lock`、本文件、`docs/HANDOFF.md`、`docs/reviews/`、`.gitignore` 白名单）。exe 仍是 02:00 用同一份代码 HEAD 构建的 82,098,331 字节产物，**不需要重打**。
- 评审证据归档：`docs/reviews/`（维护者评价 / 独立评审 cc 原文 / 发布前总审查意见），索引 `docs/reviews/README.md`。
- 依赖：新增 `requirements.lock`（33 个运行时组件，与 `THIRD_PARTY_NOTICES.md` 第 1 节和构建环境一致）；`requirements.txt` 保留版本范围。
- 干净环境复跑（两个全新 venv，2027-01-02）：
  - `requirements.txt`（当下解析到 openai 3.77.0 / reportlab 5.2.0 / pillow 13.0.0 等更新版本）→ `python app.py`：`/`、`/kb` 200；1058 tests OK（197.7s）。
  - `requirements.lock`（exe 同版本）→ `python app.py`：`/`、`/kb` 200；1058 tests OK。
- 真 Key 主流程（2027-01-02 02:41，DeepSeek 官方 Key，临时数据目录，不走真实用户数据）：上传粘贴 → 抽取 → 诊断 → JD 匹配 → 出题 → 答题 → 评估 → 优化 → 导出报告 Word / 优化稿 Word，10 步全过；耗时与结果见 HANDOFF 第 61 条。
- 仍在做/待做：演示视频、试点数据导出与脱敏、发布后 24 小时检查（tag 与 GitHub Release 已于 2027-01-02 完成，见第十节）。

## 十、发布记录 · v3.0.0（2027-01-02）

- **Tag**：`v3.0.0` → `b26953a`（"职途 AI v3.0.0"），已推送到 origin。
- **GitHub Release**：https://github.com/SSChara007/zhitu-ai/releases/tag/v3.0.0 ，发布 2027-01-02 13:06（UTC+8），非草稿、非预发布；正文来自 `D:\builds\zhitu-ai\release_notes_v3.0.0.md`（改了什么 / 升级注意 / 已知问题 / 快速开始三行 / 附件校验 / 许可与隐私）。
- **附件（API digest 已核对）**：
  - `zhitu-ai-v3.0.0.exe` — 82,098,331 字节，sha256 `493ABF463F93A7D1ECE230C3DBC2546E5C80E4E5DE138358161A8B661E6D57EE`（与本地 `职途AI.exe`、桌面 exe 一致）
  - `zhitu-ai-v3.0.0-windows.zip` — 81,642,680 字节，sha256 `0FBAFC6AB06299BD730E9014DB7DCC0512357411C4306134E3F82645E3023F6F`（桌面 `职途AI-用户版-v3.0.0.zip` 同步重建：exe + 使用说明 + 示例文件 + `LICENSE` + `THIRD_PARTY_NOTICES.md` + `licenses/`；附件名去掉中文前缀）
  - `THIRD_PARTY_LICENSES-v3.0.0.zip` — 119,606 字节，sha256 `C777651610ABD1AE4770702C1B5212FEE3CDF5507188010F7C7A1643E718040D`
- 说明：GitHub Release 附件名会剥掉非 ASCII 字符，所以 exe 的附件名是 `zhitu-ai-v3.0.0.exe`；zip 内的可执行文件仍是 `职途AI.exe`。
- 打包产物没有重打：exe 仍是 2027-01-02 02:00 用代码 HEAD `d45bc63` 构建的 82,098,331 字节（tag 打在其后的发布收尾提交 `b26953a` 上）。
- 发布后一致性：GitHub 返回的 asset digest 与本地 exe 的 SHA256 一致；本机直连 release 下载过慢（420s/6.3MB）未跑完，正常网络下可再复核一次。
- 发布后（2027-01-02 18:17 ≈ 发布后 5h）：Release 正文修正一处文案（「有副作用页面带缓存」→「有副作用页面禁止缓存（no-store，全局 after_request 设置）」，只改正文未改代码）；
  附件下载数：exe 3 / windows.zip 1 / 许可包 1（含发布当天自查与断点下载）。首次下载核验见对应勾选项。
- 演示视频：待定（录 60s 无 Key 示例体验，或标为“v3.0.0 不做，留待 v3.1”）。首日 24h 反馈记录待 2027-01-03 补。
