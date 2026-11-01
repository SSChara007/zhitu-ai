# 发布清单 · 职途 AI v3.0.0

> 每次发版照着从上往下打勾。任一项没勾，就不要打 tag。
> 最后更新：2026-10-31（v3.0.0 成果物已打包并实测启动）

## 一、版本与代码

- [x] `config.py` 的 `APP_VERSION` 已改成本次版本号（页脚、README 徽章同步）
- [x] 工作区干净：`git status --porcelain` 无输出
- [x] 提交按功能分批，提交信息写清"改了什么、为什么"
- [ ] `git tag v3.0.0`（tag 打在最终发布提交上，不打在中间态）

## 二、测试

- [x] 单元测试全过：`python -m unittest discover -s tests\unit -t .` → **107 tests OK**
- [x] 用例数量没有比上一版减少（当前基线：9 个文件 / 107 条）
- [ ] 手工走一遍主流程：上传 → 诊断 → 匹配 → 面试 → 评估 → 优化 → 导出（需真 Key，决赛前做一次并记录）
- [x] 没配 Key 时的降级路径正常（首页提示设置 Key，不白屏不报错）——实测：无 Key 启动，`/`、`/resume`、`/kb`、`/progress` 全部 200，首页出现"设置 API Key"提示

## 三、README 与截图

- [x] 6 张截图与当前界面一致（`docs/screenshots/`，被 README 引用）——2026-11-01 两轮重拍：第二轮按加宽后的布局与背景互动层重出，渲染参数 `--size 1280,800 --scale 2`（首页 `1280,1000`），面试页需单独跑 `shot_interview.js` 抓"答题中"那一屏
- [ ] 快速开始能照着走通（`pip install -r requirements.txt` → `python app.py`）
- [x] 打包命令与产物大小描述准确（exe ≈ 76MB，实测 76.06MB）
- [x] 中英双版 README 的"隐私"段表述一致（均已写明第三处落盘：可选的本地复盘）

## 四、打包

- [x] 从**干净工作区**打包：`python -m PyInstaller --noconfirm 职途AI.spec`
- [x] 产物放 `D:\builds\zhitu-ai\dist\`，**不要**留在源码目录
- [x] 新 exe 双击可启动、自动开浏览器、首页能填 Key（实测 `GET /` 200、`GET /kb` 200、页脚 v3.0.0）
- [x] 旧 `build\` 先清掉再打（用 `--clean`，产物落在 D:\builds）

## 五、合规与许可

- [x] 入库文件扫描不到 API Key：`git grep -n -I -E "sk-[0-9A-Za-z]{20,}"` 无输出
- [ ] `LICENSE`（MIT）、`THIRD_PARTY_NOTICES.md`、`licenses/` 齐全且与依赖版本对得上（文件齐，版本待核）
- [ ] 隐私表述复核：本地优先但**非离线**；简历/JD/作答正文会发给所配模型且**未脱敏**；不落盘、无账号、无遥测
- [x] 页面"AI 生成内容仅供参考，请人工复核"仍在
- [ ] 示例数据（`examples/`）不含任何真实个人信息

## 六、发布

- [ ] GitHub Release 标题 `v3.0.0`，正文写"改了什么 / 升级注意 / 已知问题"
- [ ] 上传 `职途AI.exe`，并注明校验方式（文件大小或 SHA256）
- [ ] Release 正文贴快速开始三行命令，不要求用户读完整 README
- [ ] 发完在本文件打勾，并把新基线（版本、用例数、exe 大小）记到 `docs/HANDOFF.md` 第二节

## 七、发布后 24 小时

- [ ] 自己从 Release 页下载一次 exe 试跑（确认上传的包和本地一致）
- [ ] 记录首日反馈到 `docs/HANDOFF.md` 的"下一步候选"
- [ ] 若有紧急问题，回滚方式是 `git revert` + 重新打包，不回滚已发布 tag
