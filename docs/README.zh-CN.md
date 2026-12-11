# Orbit (`agy-orbit`)

**本地 Antigravity 负责构建求证，网页端 Gemini 负责领航把关——双星协同推进，直至需要人类拍板才停机。**

**简体中文** | [English](../README.md)

**Orbit** 是一个**零第三方依赖**的 **Google Antigravity 插件与技能包（`/orbit`）**。它通过浏览器原生远程调试协议（CDP `127.0.0.1:9222`，自动绕过系统代理），将本地每一个 Antigravity 会话 **1 对 1 持久绑定**到一个专属的网页端 **`gemini.google.com`（支持 Task 与 Chat 双模式）** 线程。

无需消耗宝贵的 Antigravity 周模型额度，也无需动用 AI Studio API 赠金：Orbit 充当极简、可靠的本地 ↔ 网页端通信底座——自动打包 diff 静默上传、前置拦截敏感文件与密钥、精准切换 `Task` / `Neon` 及思考等级并提取干净 Markdown；由高智商的本地 Agent 直接读懂审阅结论，自主求证修复、反驳或停机问人。

## 前置依赖与一次性登录

| 依赖项 | 说明 |
| :--- | :--- |
| **Antigravity** | 已安装 `agy` CLI、Antigravity App 或 Antigravity IDE |
| **Python 3.9+** | 100% 基于标准库实现，**无需 `pip install` 任何第三方包**，也无需 Node.js 或 Playwright |
| **Chromium 内核浏览器** | Google Chrome（136+）、Brave 或 Edge；Orbit 会启动独立用户目录 `~/.gemini-task-reviewer`（`127.0.0.1:9222`），与日常主力浏览器完全隔离 |
| **一次性登录 Google 账号** | 首次运行 `--doctor` 时在弹出的专用 Chrome 窗口登录一次 `https://gemini.google.com/app`（登录态持久化保存）。Google AI Pro/Ultra 账号可自动启用 **Task** 与 **Neon**；普通免费账号建议设 `--mode chat --model auto` |
| **GitHub 授权（仅 `--context github` 需要）** | 只有用云端 Task 拉取**私有** GitHub 仓库时，才需在 Gemini 左侧 **Settings > Connected Apps** 开启 **GitHub**；默认 `--context auto` 直接走本地 diff / 附件上传，**零强制 `git push`** |
| **系统代理兼容** | 访问本地 `127.0.0.1:9222` 强制直连绕过 `HTTP_PROXY`/`HTTPS_PROXY`；而专用 Chrome 访问 `gemini.google.com` 仍正常走你的系统代理 |

## 安装方式

### 方式一：一句话 Prompt 安装（推荐）

直接把下面这句话发给 **Antigravity（`agy` CLI 或 App）**，即可全自动完成拉取、严格校验、插件安装并拉起专用浏览器等你登录一次：

```text
请帮我把 https://github.com/vimday/agy-orbit.git 克隆到 ~/.local/share/agy-orbit-src，依次执行 agy plugin validate --strict . 与 agy plugin install . 完成安装，然后运行 python3 ~/.gemini/config/plugins/orbit/skills/orbit/scripts/orbit.py --doctor 拉起专用审阅浏览器让我登录一次 Google 账号。
```

### 方式二：命令行手动安装

```bash
git clone https://github.com/vimday/agy-orbit.git
cd agy-orbit

# 严格校验并安装 Antigravity 插件 (/orbit)
agy plugin validate --strict .
agy plugin install .

# 启动专用审阅 Chrome 并校验就绪（首次弹窗时登录一次 gemini.google.com）
python3 skills/orbit/scripts/orbit.py --doctor
```

*(独立 Skill 安装：`./scripts/install.sh --skill-only`；多 AI 共用仓库可附带 `./scripts/install.sh --attach-repo /path/to/repo` 写入 `.git/info/exclude` 隐藏的 `GEMINI.md` 提示；Windows PowerShell 用户执行 `powershell -ExecutionPolicy Bypass -File .\scripts\install.ps1 -Plugin`。)*

## 灵活配置（模式、模型与思考等级）

Orbit 所有运行参数**均不写死**，按 **4 层优先级**生效（`CLI 参数 > 环境变量 > 仓库级 .orbit.json > 全局 ~/.config/agy-orbit/config.json > 内置默认值`）：

| 配置项 | 默认值 | 环境变量 | 可选值与说明 |
| :--- | :--- | :--- | :--- |
| `--mode` | `task` | `ORBIT_MODE` | `task`（深度任务模式）或 `chat`（轻量对话模式） |
| `--model` | `Neon` | `ORBIT_MODEL` | Gemini 网页端模型菜单任意名称（如 `Hydrogen`、`Neon`、`Carbon`），或 `auto` |
| `--thinking` | `auto` | `ORBIT_THINKING` | 对话模式模型菜单内的「思考等级」（`auto`、`low`、`medium`、`high`）；任务模式保持默认 |
| `--context` | `auto` | `ORBIT_CONTEXT` | `auto`（`<=5KB` 内联、`>5KB` 无弹窗附件上传）、`diff`、`upload`、`github`（自动通过「导入代码」拉取分支，失败时可安全回退已提交增量 Diff）、`none` |
| `--preset` | `none` | `ORBIT_PRESET` | 可选高阶协作协议（`none`、`audit`、`recheck`、`premortem`、`research`），内建零信任 commit 锚定、证伪优先反顺从、Task 只读沙箱卫生与 `VERDICT:` 机读头 |
| `--base` | *(不设)* | *(CLI)* | 指定增量 Diff 基线或区间（如 `origin/main`、`a..b`，或 `auto` 自动计算 `last_commit..HEAD`） |

```bash
# 查看当前目录最终生效的完整配置
python3 skills/orbit/scripts/orbit.py config show

# 持久化保存你的全局默认偏好（加 --scope workspace 可写入当前仓库 .orbit.json）
python3 skills/orbit/scripts/orbit.py config set --mode task --model Neon --thinking high

# 单次运行临时覆盖为 Chat + Carbon + 低思考
python3 skills/orbit/scripts/orbit.py --mode chat --model Carbon --thinking low -m "快速核对逻辑"
```

## 真实闭环实录（量化研究与低延迟工程脱敏示例）

```text
[本地 agy]   完成滚动 VWAP 信号模块与回测脚本，本地 cargo test 42 项全绿。
             ──► Orbit 第 1 轮 (--mode task --model Neon --context auto)

[网页 Gemini] - [Critical] crates/alpha/src/vwap.rs:84 — 窗口切片使用了 bar close_ts 而非
               arrival_ts，跨桶边界存在 2-4ms 未来 Tick 泄漏（前视偏差）。
             - [Minor] 建议将结构体 BucketAcc 改名为 RollingBucket。

[本地 agy]   本地构造乱序 Tick 单测证实前视偏差属实，已改为 arrival_ts 并补齐断言；
             命名改动无实质收益，保持最小 Diff 不改名。
             ──► Orbit 第 2 轮 (自动路由回同一网页线程，增量上传补丁)

[网页 Gemini] arrival_ts 修复无误。请在样本内验证集跑滚动验证，汇报 Sharpe 与换手率变化。

[本地 agy]   跑完样本内验证集（Sharpe +0.18，换手 +4%）。后续步骤涉及封存测试集与实盘风控上限。
             ──► Orbit 第 3 轮 (同一网页线程，--context none)

[网页 Gemini] 封存测试集不可重复试错，建议停下来请人拍板：
             - 方案 A（推荐）：冻结当前超参，由人工授权执行单次封存集终验。
             - 方案 B：先在样本内验证集增加 L1 换手惩罚项压低换手，暂不触碰封存测试集。

[本地 agy]   向人类展示方案 A / B 利弊并等待确认。
```

## 核心设计特点

1. **极简纯原语，告别重型状态机**：只有 3 个退出码（`0` 成功返回回复、`2` 浏览器/登录/审批中断、`15` 敏感信息拦截），砍掉硬编码模板与外部状态机，让本地 `agy` 自主完成理解、求证、反驳（`--context none`）或停机问人。
2. **模块化零依赖 + 绕代理 CDP**：核心拆分为职责单一的 `orbit_lib/` 包（纯 Python 3.9+ 标准库实现 `RFC 6455` WebSocket 与 `ProxyHandler({})` 直连），在 Clash / Surge / Mihomo 与 Strict `mypy` + `ruff` 规范下稳定运行。
3. **无弹窗静默传包（零强制 `git push`）**：`--context auto` 超 `5KB` 自动走 CDP `DOM.setFileInputFiles` + `Page.setInterceptFileChooserDialog` 无弹窗上传 `orbit-bundle-rNN.md`。
4. **1 对 1 会话绑定、后台免打扰交互与自愈传输**：自动按 `ANTIGRAVITY_CONVERSATION_ID`（`conv:<uuid>`）绑定唯一网页线程，首轮设定参数后尊重人工中途切模型（`--apply-settings` 可强制覆盖）；启用 Chromium 焦点模拟 + Quill 安全清稿避免后台提交失效与抢焦；严格隔离发送/停止按钮、多信号识别滞留 `停止回答` 与内联安全确认卡、择优规避重复僵尸标签页、轮询途中 WebSocket 瞬断自动重连，并无损提取 KaTeX 公式为标准 `$...$` / `$$...$$`。
5. **先进对抗协作协议（`--preset` 与 `--base auto`）**：内置可选 `audit` / `recheck` / `premortem` / `research` 协议与 `references/prompt-recipes.md`（零信任快照校验防盲审、先证伪再签字、Task 禁 `rm` 沙箱卫生、多 commit 增量 Diff、长线程 `round >= 12` 蒸馏换棒提示）。
5. **严格外发脱敏与隐私防护**：拦截 `.env*`、`*.pem`、`*.key`、`*.secret`、`keys/*`、`*credentials*.json`、密钥正则及 `.orbitignore` 自定义规则（`exit 15`）；开启 `--redact` 时物理剥离整块敏感文件 diff 并脱敏内联密钥；`--inspect-dom` 自动剔除侧边栏历史对话标题。

## 工程质量检查与单测

```bash
ruff check .
ruff format --check .
mypy skills/orbit/scripts tests
HTTP_PROXY=http://127.0.0.1:1 HTTPS_PROXY=http://127.0.0.1:1 python3 -m unittest discover -s tests -v
```
