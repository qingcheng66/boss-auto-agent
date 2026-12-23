# BOSS Auto Agent — AI 智能选岗与防风控打招呼工作台

> **致谢与二开说明**：本项目基于 **[xiao-chen-ai/seeking-stars](https://github.com/xiao-chen-ai/seeking-stars)（觅星小臣）** 的浏览器脚本与本地服务联动思路进行**全开源重构与二次开发**。
> 原项目以闭源二进制桌面端分发，本项目将其彻底重构为**完全透明开源的 Python 本地轻量服务 + 纯净浏览器脚本工作台**，接入本机 `opencode serve` 免费模型，零闭源黑盒、零外部商业引流、零 API 费用。
>
> ⚠️ **仅限个人学习与非商业用途**（遵循原项目非商业使用原则，请遵守招聘平台使用规范并合理控制频率）。

---

## 核心特性（相对原项目的二开升级）

1. **完全开源透明，复用日常浏览器（零反爬、免扫码）**
   * 不再依赖闭源桌面安装包，也不再使用易触发 BOSS 安全校验重定向的 Playwright 接管模式；
   * 本地起一个轻量 HTTP 服务（`127.0.0.1:18765`），配合纯净油猴/脚本猫脚本（仅连 `localhost`），日常未启动服务时完全隐身，启动后自动在 BOSS 页面弹出可自由拖拽/缩放的悬浮工作台。
2. **随用随启的免费大模型引擎（零 API 费用）**
   * 自动随用随启本机 `opencode serve --pure`，**强校验仅使用 `opencode/*-free` 免费模型**（绝不消耗付费订阅额度），支持在面板顶栏实时热切换免费模型；
   * 达到每日上限或在面板点「收工关服务」时自动回收全部后台进程，平时零占用。
3. **「人物肖像 + 硬性门槛 + 两级 AI 提示词」精准高速筛选**
   * **👤 人物肖像页**：支持直接上传 **PDF 简历**（本地 `pypdf` 解析，不传第三方）或粘贴文字，AI 自动提取年龄、学历、专业、技能、实习与项目经历，全局自动注入筛选决策；
   * **① 硬性门槛 + BOSS 原生筛选栏联动**：全职/实习、工作经验多选、目标地区（支持自然语言 AI 解析为城市胶囊），保存后自动同步刷新 BOSS 顶部原生筛选栏，0ms 拦截无关岗位；
   * **② 批量卡片预筛 + 完整 JD 终审**：一次打包预筛 8 张列表卡片（~2s），不符废卡零 DOM 点击直接跳过，既提速 4~5 倍又大幅降低网页点击频率。
4. **防风控与永久本地去重**
   * 本地 SQLite 永久存储（无 1,000 条截断限制），支持历史去重、同公司 14 天冷却保护（支持外包/子公司别名归并）以及 **一键导出 CSV**；
   * 内置拟人化随机停顿、周期性休息、每日/每小时/单次三重配额熔断、滑块/上限弹窗实时急停。

---

## 快速开始（拿到 API Key，3 分钟跑起来）

### 需要准备的 3 样东西
1. **Python 3.10+**（本地服务与 PDF 解析，下方一键脚本会自动建 `.venv` 装依赖）
2. **一个 API Key**（推荐使用 **OpenCode Go API Key**，也支持 DeepSeek / Agnes / 硅基流动 / 智谱等；用直连 API 模式**无需安装 OpenCode CLI**）
3. **浏览器扩展**：Chrome / Edge 安装 **脚本猫（ScriptCat）** 或 **篡改猴（Tampermonkey）**

### 1. 一键安装依赖

**macOS / Linux（终端复制这一行回车即可）**：
```bash
curl -fsSL https://raw.githubusercontent.com/qingcheng66/boss-auto-agent/main/install.sh | bash
```

**Windows (PowerShell)**：
```powershell
irm https://raw.githubusercontent.com/qingcheng66/boss-auto-agent/main/install.ps1 | iex
```

> 💡 **说明**：如果你用 **API Key 直连模式**（如 OpenCode Go Key），**不需要安装 OpenCode CLI**；若安装脚本提示未检测到 OpenCode / npm，可直接忽略。
>
> 🌐 **国内网络环境说明**：
> * `install.sh` 已内置 **清华 PyPI 源** 与 **npm 淘宝镜像（`registry.npmmirror.com`）** 自动兜底；
> * 若需改用 OpenCode CLI 模式且官方源较慢，可手动运行：
>   ```bash
>   npm install -g opencode-ai --registry=https://registry.npmmirror.com
>   ```
> * **运行时注意**：`opencode` 相关服务端位于海外，国内部分网络直连可能不稳定，建议开启稳定代理（本项目已自动让 `127.0.0.1` 本地通信绕过代理，不会与系统代理冲突）。

<details>
<summary>或手动分步安装（点击展开）</summary>

```bash
git clone https://github.com/qingcheng66/boss-auto-agent.git
cd boss-auto-agent
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp config.example.yaml config.yaml
# 仅使用 OpenCode CLI（免费模型 / Go CLI）时才需要下面这行：
# curl -fsSL https://opencode.ai/install | bash
```
</details>

### 2. 导入浏览器脚本（仅首次）
1. 打开浏览器扩展 **脚本猫 / Tampermonkey** → 新建脚本；
2. 将 [userscript/boss_ai_panel.user.js](userscript/boss_ai_panel.user.js) 的全部内容粘贴保存。

### 3. 启动并填写 API Key（最关键）
* **macOS**：直接双击根目录的 `启动BOSS助手.command`（或终端运行 `.venv/bin/python main.py serve`）；
* **Windows**：直接双击根目录的 `启动BOSS助手.bat`（或在项目目录终端运行 `.\.venv\Scripts\python.exe main.py serve`）；
* **填写 Key（仅首次，交互引导）**：
  1. 终端出现驱动方式菜单时，输入 **`5`**（直连大模型 API）并回车；
  2. 平台列表直接回车选 **`1`（OpenCode Go 直连 API · 推荐）**；
  3. 粘贴你拿到的 **API Key** 并回车；
  4. 默认模型直接回车选 **`1`（`hy4-flash`）**（也预置了 `deepseek-v4.1-flash`、`qwen3.8-flash`、`glm-5.3-flash`、`minimax-m3.1-flash`）；
  5. 程序会自动做一次**连通性测试**，通过后自动将 Key 保存到本地 `config.yaml`（已在 `.gitignore` 中，不会上传 GitHub）。以后每次启动**直接回车选 `[1]`** 沿用即可！

> 📌 **也可以手动改配置文件填 Key**：打开本地 `config.yaml`，在 `llm` 下设置 `mode: api`，并在 `llm.api.api_key` 中填入你的 Key（`base_url` 填 `https://opencode.ai/inference/go/openai/v1`，`model` 填 `hy4-flash`）。
>
> 如已安装 OpenCode CLI，也依然可在启动菜单选 **`[2]` OpenCode 免费模型** 或 **`[3]` OpenCode Go CLI 模式**。

### 4. 打开 BOSS 直聘开始使用
1. 打开日常已登录的 Chrome / Edge 进入 [BOSS 直聘职位页](https://www.zhipin.com/web/geek/jobs)，工作台自动弹出；
2. 首次建议在 **`👤 肖像`** 页上传 PDF 简历 → 在 **`✍️ 选岗`** 页确认硬门槛、目标城市与提示词；
3. 面板**右上角下拉框**可随时热切换预置模型（无需重启服务）；
4. 先用 **「试运行」** 观察 AI 打分，满意后切 **「正式模式」** 即可自动打招呼。

---

## 项目结构

```text
boss-auto-agent/
├── main.py                       # CLI 入口（serve / import / stats / test-ai）
├── config.example.yaml           # 配置模板（运行前复制为 config.yaml）
├── 启动BOSS助手.command            # macOS 双击即启快捷脚本
├── 启动BOSS助手.bat                # Windows 双击即启快捷脚本
├── requirements.txt              # Python 依赖
├── src/
│   ├── server.py                 # 本地轻量 HTTP API 服务（127.0.0.1:18765）
│   ├── llm_client.py             # 临时 opencode serve 免费模型客户端（批量预筛/终审/地区与肖像解析）
│   ├── db.py                     # SQLite 永久去重库与 CSV 导出数据层
│   ├── risk_guard.py             # 配额熔断、拟人节奏与风控检测
│   ├── filter_engine.py          # 规则过滤器
│   └── import_history.py         # 脚本猫历史记录 JSON 导入工具
└── userscript/
    └── boss_ai_panel.user.js     # 可拖拽缩放的 BOSS 直聘多标签悬浮工作台
```

## 路线图（Roadmap）
- [x] 本地免费 OpenCode 服务随用随启与自动回收
- [x] 人物肖像 PDF/文本 AI 提取与全局联动
- [x] 硬性门槛（全职/实习、经验、AI 地区胶囊）+ BOSS 原生筛选栏同步
- [x] 批量卡片 AI 预筛 + 完整 JD 终审 + 一键导出 CSV
- [ ] Phase 2：聊天页单串行防串人监听 + 回复率自动回写 + 按岗位 JD 现场定制简历投递

## License
Non-Commercial MIT License — 仅限个人学习与非商业用途，详见 [LICENSE](LICENSE)。二次开发致谢 [xiao-chen-ai/seeking-stars](https://github.com/xiao-chen-ai/seeking-stars)。
