# Orbit (`agy-orbit`)

**本地 Antigravity 负责构建求证，网页端 Gemini 负责领航把关——双星协同推进，直至需要人类拍板才停机。**

**简体中文** | [English](../README.md)

**Orbit** 是一个**零第三方依赖**的 **Google Antigravity 插件与技能包（`/orbit`）**。它通过浏览器原生远程调试协议（CDP `127.0.0.1:9222`，强制绕过系统代理），将本地每一个 Antigravity 会话 `conversationId` **1 对 1 持久绑定**到一个专属的网页端 **`gemini.google.com`（支持 Chat 与 Task 双模式）** 线程。

无需消耗宝贵的 Antigravity 周模型额度，也无需动用 AI Studio API 赠金：本地主控负责改代码、跑单测/回测与独立核实；网页端 Gemini（可锁死 Neon / Carbon）负责方案拷打、代码与实验审计，并通过四态决策协议驱动本地持续推进，直到彻底收敛（`PASS_DONE`）或遇到架构分叉/高危红线（`NEEDS_HUMAN_DECISION`）精准停机交给人拍板。

## 真实闭环实录（量化研究与低延迟工程脱敏示例）

```text
[本地 agy]   完成滚动 VWAP 信号模块与回测脚本，本地 cargo test 42 项全绿。
             ──► Orbit 第 1 轮 (--mode chat --context upload --preset research-audit)

[网页 Gemini] [VERDICT]: NEEDS_REVISION
             ## 1. 审阅建议
             - [Critical] crates/alpha/src/vwap.rs:84 — 窗口切片使用了 bar close_ts 而非
               arrival_ts，跨桶边界存在 2-4ms 未来 Tick 泄漏（前视偏差）。
             - [Minor] 建议将结构体 BucketAcc 改名为 RollingBucket。

[本地 agy]   本地构造乱序 Tick 单测证实前视偏差属实，已改为 arrival_ts 并补齐断言；
             命名改动无实质收益，附反证保持最小 Diff。
             ──► Orbit 第 2 轮 (自动路由回同一网页线程，增量上传补丁)

[网页 Gemini] [VERDICT]: PASS_CONTINUE
             ## 3. 下一步规划
             - 在样本内验证集跑滚动验证，汇报修正后的 Sharpe 与换手率变化。

[本地 agy]   跑完样本内验证集（Sharpe +0.18，换手 +4%）。后续流程涉及封存测试集与实盘风控参数。
             ──► Orbit 第 3 轮 (同一网页线程)

[网页 Gemini] [VERDICT]: NEEDS_HUMAN_DECISION
             ## 4. 决策选项与建议
             - 停机原因：封存测试集不可重复试错，且换手上限触及实盘风控红线。
             - 方案 A（推荐）：冻结当前超参，由人工授权执行单次封存集终验。
             - 方案 B：先在样本内验证集增加 L1 换手惩罚项压低换手，暂不触碰封存测试集。

[Orbit]      返回退出码 14 -> 自动生成 decision-brief.md 决策简报并干净停机。
```

## 核心架构亮点

1. **全链路防翻车加固**：
   - **免疫系统代理（Clash / Surge / Mihomo）**：Python 使用 `ProxyHandler({})`、Shell 使用 `curl --noproxy '*'`、PowerShell 显式关闭 `UseProxy`，确保 `127.0.0.1:9222` 永远直连不卡死。
   - **杜绝假 PASS（`EXIT_VERDICT_UNKNOWN = 13`）**：缺少标准 `[VERDICT]` 标签时自动在同一线程追问一次补全格式；遇到仓库 404、配额耗尽或网页报错绝不返回 `0`。
   - **干净 Markdown 提取与长任务防截断**：不触发 `TrustedTypes` 报错的前提下剥离 Thinking 思考折叠块与 `"Copy code"` 按钮噪声，还原 fenced 代码块；Task 模式下识别进度条与长静默窗口，防止半截截断；支持防串台 Tab 自动导航恢复。
2. **四态推进协议 + `--decision` 一键恢复**：
   - `PASS_DONE (0)`：全部达标，直接交付；
   - `PASS_CONTINUE (20)`：当前里程碑通过且下一步清晰无风险，自动继续推进下一阶段；
   - `NEEDS_REVISION (10)`：本地先求证（可附测试反证驳回误判），修复真问题并跑通 `复核标准` 后重审；
   - `NEEDS_HUMAN_DECISION (14)`：遇到方向二选一或风险红线立即停机生成 `decision-brief.md`；人工拍板后用 `--decision "采用方案 B"` 一键带回原线程继续巡航。
3. **三种上下文投递模式（默认零 `git push`，不撞仓库红线）**：
   - `--context auto`（默认）：Diff `<= 5KB` 内联发送，超出 `5KB` 自动打包并通过 CDP（`DOM.setFileInputFiles` + `Page.setInterceptFileChooserDialog`）静默作为附件上传，彻底绕开输入框长度限制，无需 `git commit` 或 `git push`；
   - `--context upload`：强制以附件包（`orbit-bundle-rNN.md`，含未追踪新文件）上传完整上下文与补丁，Chat 与 Task 均适用；
   - `--context github`：在用户允许 push 的分支上由云端 Gemini Task 拉取全仓审计。
4. **原生 `Stop` Hook + `conversationId` 隔离（同仓 Claude / ChatGPT 零干扰）**：
   - 支持以官方插件方式安装（`agy plugin install .`），优先按 Antigravity `conversationId` 1 对 1 绑定线程（不再因同一 `main` 分支跑多个任务而串线）；
   - 通过 `orbit.py auto on|off` 开关 `<50ms` 非阻塞 `Stop` Hook 巡航门禁，平时普通问答零开销，同仓库的 Claude Code 与 ChatGPT 完全无感。
5. **外发敏感信息拦截、模型校准 + 本地全量留痕**：
   - 发送前自动扫描私钥、API Token、`.env*`、`*.pem`、`*.key`、`*.secret`、`keys/*`、`*credentials*.json`、`*secrets.{json,yaml,yml,toml}` 及 `.orbitignore` 自定义规则（可参考 `.orbitignore.example` 配置 `INTERNAL_NOTES.md` 或封存目录），命中即阻断（`exit 15`），支持 `--dry-run` 预览与 `--expect-model` 模型漂移提醒；
   - 记录 `(commit, diff_hash)` 指纹（含未追踪文件）阻止无改动空转（`exit 16`）；每轮完整收发记录按会话落盘在 `~/.local/share/agy-orbit/logs/`。

## 安装与初始化

```bash
git clone https://github.com/vimday/agy-orbit.git
cd agy-orbit
```

### 1. 安装插件或独立 Skill

```bash
# 方式一（推荐）：校验并安装完整 Antigravity 插件（含 /orbit 斜杠技能 + Stop Hook 自动巡航）
agy plugin validate --strict .
agy plugin install .

# 方式二：仅安装 /orbit 技能（或通过 --attach-repo 挂载 worktree 兼容的 .git/info/exclude 门禁）
./scripts/install.sh --skill-only
./scripts/install.sh --attach-repo /path/to/your/repo
```

Windows PowerShell 用户可执行：
```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\install.ps1 -Plugin
```

### 2. 首次启动专用审阅浏览器

```bash
python3 skills/orbit/scripts/orbit.py --doctor --expect-model "Neon"
```

首次运行会自动以独立目录 `~/.gemini-task-reviewer` 启动 Chrome（满足 Chrome 136+ 安全要求，与主力浏览器隔离）。在窗口中登录一次 `https://gemini.google.com/app` 即可；Orbit 默认使用 **Task 模式（`--mode task`）并自动切换至高思考深度 `Neon` 模型（`--model Neon`）**，如需轻量对话或保持账号默认模型可传 `--mode chat --model auto`。

## 常用预设与诊断命令

- **四种内置角色预设（`--preset`） & 中英双语（`--lang zh|en`）**：
  - `code-review`：系统级并发、边界、热路径延迟与正确性审计；
  - `plan-grill`：动工前高强度方案拷打与隐含假设排查；
  - `research-audit`：量化回测/实验方法论、样本泄漏与封存集边界审计；
  - `autopilot`：多阶段里程碑持续推进，遇红线自动停机生成决策简报。
- **前端改版 5 秒自检**：运行 `python3 skills/orbit/scripts/orbit.py --inspect-dom` 输出脱敏选择器匹配报告，无需改代码即可在 `~/.config/agy-orbit/selectors.json` 热覆盖。

## 运行测试套件

```bash
HTTP_PROXY=http://127.0.0.1:1 HTTPS_PROXY=http://127.0.0.1:1 python3 -m unittest discover -s tests -v
```
