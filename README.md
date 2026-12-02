<div align="center">

<img src="app/static/icon.svg" width="96" height="96" alt="AntigravityWeb Logo" />

# AntigravityWeb

### 在你自己的服务器上部署 Google Antigravity，用任何设备的浏览器随时登录使用

**对标 [ClaudeWeb](https://github.com/isAlexYoung/ClaudeWeb) 打造的自托管反重力（Antigravity）Web 工作台：集流式对话、项目隔离、文件管理、代码编辑与 Diff 对比、内置交互式终端及实时 Artifacts 沙盒预览于一体。**

</div>

---

## ✨ 核心特性

- **🔐 独立密码安全鉴权（无设备数量上限）**：采用 `PBKDF2-SHA256`（20 万次迭代）+ `HMAC` 无状态会话签名 + IP 防暴力破解锁定，支持手机、平板、多台电脑**不限数量同时在线**，修改密码后一键强制所有旧设备下线。
- **📊 实时模型额度监控与三态账号徽章**：原生解析 `agy -p /usage` 与 `/credits`，实时可视化展示 **Gemini 系列** 与 **Claude / GPT 模型** 的 5 小时窗口及每周剩余百分比进度条、重置倒计时与附加点数；左下角徽章精准区分 `⚪ 未安装 CLI` / `⚠️ 账号未登录` / `✅ 已登录 · Gemini XX%`，支持一键退出或切换 Google 账号。
- **💻 本机电脑免上传直连与桌面会话同步（反重力版 CMCP）**：配套轻量客户端 `local_bridge.py`（Windows 可直接双击 `启动本机连接器.bat`），无需公网 IP 即可建立加密反向 WebSocket 隧道 + 自动挂载本地 MCP 工具，让云端 Agent **免上传直接受控读写你电脑上的授权文件夹**，并自动增量同步本机 Antigravity 桌面客户端历史对话。
- **🤖 官方 `agy` CLI 流式驱动**：原生对接 `agy -p --output-format stream-json` 与 `--conversation` 多轮上下文恢复，实时流式展示 **思考链（Thinking）**、**工具调用状态卡片（Tool Calls）**、Token 用量，支持随时切换模型、推理强度（Effort）与权限模式（`Auto` / `Sandbox` / `Plan` / `全自动`），支持一键 `⏹️ 停止` 中断。
- **📂 文件管理与代码 Diff 对比**：内置工作区安全沙盒目录树、上传/下载、新建/删除、在线代码编辑器（支持 `Ctrl+S` 保存）以及红绿高亮的 Unified Diff 变更对比（自动兼容 Git 仓库与无 Git 快照对比）。
- **🖥️ 内置交互式网页终端（xterm.js）**：在 Linux 服务器上自动启用完整 POSIX `pty` 伪终端（支持 `agy` 登录交互、`vim`、`htop`、彩色输出与窗口自适应缩放），最小化侧边栏时后台保持终端连接不断开。
- **🎨 Artifacts 实时渲染面板**：自动提取并预览对话或工作区中的 **HTML 网页**（运行在独立 `Content-Security-Policy: sandbox` 隔离沙盒中，杜绝 Cookie 泄露）、**Mermaid 流程图/时序图**、**SVG** 与 **KaTeX 数学公式**。
- **📱 桌面与手机自适应（PWA）**：电脑端三栏高效协同，手机端自动折叠抽屉与全屏工具面板，专门针对中文拼音输入法（IME Composition）做回车防误触保护，支持手机浏览器「添加到主屏幕」。
- **🚇 一键 Cloudflare Tunnel 域名接入**：内置 `agyweb domain` 命令，无需开放服务器公网入站端口即可自动绑定 HTTPS 子域名。

---

## 🚀 在 Ubuntu / Debian 服务器上一键部署（推荐）

支持 **Debian 12 / 13** 与 **Ubuntu 22.04 / 24.04 / 26.04 LTS**（`x86_64` 与 `arm64` 均支持）。

### 1. 单行命令一键自动安装

以 `root` 或拥有 `sudo` 权限的用户登录服务器，直接运行：

```bash
curl -fsSL https://raw.githubusercontent.com/nihility-AKE/AntigravityWeb/main/install.sh | sudo bash
```

或者先克隆仓库再安装：

```bash
git clone https://github.com/nihility-AKE/AntigravityWeb.git
cd AntigravityWeb
sudo bash install.sh
```

安装脚本会自动完成：
1. 创建隔离运行用户 `agyweb` 与项目目录 `/home/agyweb/projects`
2. 配置 Python 虚拟环境并安装依赖至 `/opt/agyweb`
3. 自动安装官方 **Google Antigravity CLI (`agy`)**
4. 生成随机高强度初始密码，注册并启动 `systemd` 守护服务（默认仅安全监听 `127.0.0.1:3001`）

---

### 2. 访问你的 AntigravityWeb

#### 方式 A：电脑通过 SSH 隧道本地访问

```bash
ssh -L 3001:127.0.0.1:3001 root@YOUR_SERVER_IP
```

保持终端开启，浏览器访问 [http://localhost:3001](http://localhost:3001)，输入安装结束时打印的登录密码。

#### 方式 B：绑定域名供手机、平板与任意设备直接 HTTPS 登录（Cloudflare Tunnel）

在服务器上以 `root` 运行：

```bash
sudo agyweb domain
```

你可以任选两种接入模式：
- **全自动 API 模式**：按提示输入子域名（如 `agy.example.com`）、Cloudflare `Account ID`、`Zone ID` 与一次性 `API Token`（需具备 `Account -> Cloudflare Tunnel -> Edit` 与 `Zone -> DNS -> Edit` 权限；API Token 仅用于初始化创建隧道，**不会保存在服务器磁盘上**）。
- **现成 Token 模式**：若已在 Cloudflare Zero Trust 控制台手动建好指向 `http://127.0.0.1:3001` 的 Tunnel，直接执行：
  ```bash
  sudo agyweb domain --token <YOUR_TUNNEL_TOKEN>
  ```

完成后，在手机或电脑浏览器打开 `https://agy.example.com` 输入密码即可登录！

---

### 3. 完成 Antigravity 引擎授权

登录网页工作台后，任选其一即可驱动 Agent：

1. **Google 账号 OAuth 授权（推荐，完整 CLI 能力）**：
   - 点击工作台右上角 **🖥️ 终端** → 点击快捷按钮 **🚀 运行 agy 登录/交互**（或手动输入 `agy` 回车）。
   - 复制终端输出的授权链接到浏览器完成登录，将获得的授权码粘贴回终端即可。
2. **Gemini API Key 免交互授权**：
   - 点击左下角或设置面板 **⚙️ 设置** → 切换为 **Gemini API Key 免交互模式** → 粘贴密钥并保存（会自动同步 `~/.gemini/antigravity-cli/settings.json`）。
3. **免配置快速体验**：
   - 在聊天框直接发送 `/demo`，即可实时预览思考链、工具执行卡片、Mermaid 流程图与交互式 HTML Artifact！

---

## 🔗 连接你的本地电脑（免上传直接读写本机文件 & 同步桌面对话）

想在手机或网页上直接对反重力下令修改你家里/办公室电脑上的代码，或者把电脑桌面版 Antigravity 的历史对话同步到网页端？

1. 在你的本地电脑克隆或下载本仓库中的 `local_bridge.py`（Windows 用户可直接双击运行 `启动本机连接器.bat`）。
2. 或在电脑终端执行：
   ```powershell
   pip install httpx websockets
   python local_bridge.py --server https://你的域名 --allow-dir "D:\你的项目目录"
   ```
3. 连接成功后：
   - 网页右上角会亮起 **`🟢 本机已连 (你的电脑名)`**，点击即可在右侧多标签栏实时浏览、编辑并保存本机文件（无需上传/下载）。
   - 云端反重力引擎会自动挂载 `local-pc-bridge` MCP 服务，你在对话框直接说 *“读取我电脑 D 盘 xxx 文件并加上单元测试”*，云端 Agent 即可直接读写你的电脑！
   - 你本机 Antigravity 桌面客户端的历史对话会自动增量同步到网页左侧的 **`💻 本地电脑同步`** 项目下。

---

## 💻 在 Windows / macOS 本地直接运行

在当前工作区（需 Python 3.10+）可直接启动体验或二次开发：

```powershell
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
.\.venv\Scripts\python run.py --host 127.0.0.1 --port 3001
```

如需在局域网内让手机连接当前电脑测试（请确保在可信局域网内并妥善保管密码）：

```powershell
.\.venv\Scripts\python run.py --host 0.0.0.0 --port 3001
```

重置本地密码：

```powershell
.\.venv\Scripts\python run.py --set-password "YourStrongPassword123"
```

---

## 🛠️ 服务器管理命令 (`agyweb`)

| 命令 | 说明 |
| :--- | :--- |
| `sudo agyweb status` | 查看 `agyweb` 服务与 Cloudflare 域名隧道运行状态 |
| `sudo agyweb logs -f` | 实时查看服务端运行日志 |
| `sudo agyweb password` | 查看初始密码 |
| `sudo agyweb password --set` | 修改网页登录密码并使所有已登录设备立即失效下线 |
| `sudo agyweb domain` | 交互式配置 Cloudflare Tunnel 自动 HTTPS 子域名 |
| `sudo agyweb domain --status` | 查看当前绑定的域名与隧道信息 |
| `sudo agyweb domain --remove` | 卸载并移除域名隧道及可选清理云端 DNS 记录 |
| `sudo agyweb doctor` | 一键自检 Web 健康接口、`agy` CLI 与磁盘空间 |
| `sudo agyweb update` | 从 GitHub 拉取最新代码并自动热重启服务 |
| `sudo agyweb restart` | 重启服务 |
| `sudo agyweb uninstall` | 交互式一键卸载（自动清理服务、Swap、日志与授权缓存，默认保留 `/home/agyweb/projects`） |
| `sudo agyweb uninstall -y --delete-projects` | 免确认全自动彻底卸载（连同代码目录与 `agyweb` 系统账户一并清除） |
| `sudo bash uninstall.sh` | 独立一键卸载脚本（即使 `/usr/local/bin/agyweb` 已删除也可清理残留） |

---

## 📄 声明与许可

本项目为独立自建/开源项目，与 Google 官方无隶属或背书关系。使用 `agy` CLI 或 Gemini API 时请遵守 Google Antigravity 服务条款。采用 MIT License 开源。
