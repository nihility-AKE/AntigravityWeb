#!/usr/bin/env bash
# AntigravityWeb One-Click Installer for Debian 12/13 & Ubuntu 22.04/24.04/26.04
# Supports 1C/1G VPS (auto-Swap) and side-by-side coexistence with ClaudeWeb!
set -euo pipefail

APP_DIR="/opt/agyweb"
DATA_DIR="/var/lib/agyweb"
APP_USER="agyweb"
LOG_DIR="/var/log/agyweb"
LOG_FILE="${LOG_DIR}/install.log"
REPO_URL="${AGYWEB_REPO_URL:-https://github.com/nihility-AKE/AntigravityWeb.git}"

if [[ "${EUID}" -ne 0 ]]; then
  echo "❌ 请以 root 身份或使用 sudo 运行安装脚本：" >&2
  echo "   sudo bash install.sh" >&2
  exit 1
fi

mkdir -p "${LOG_DIR}"
chmod 700 "${LOG_DIR}"
exec > >(tee -a "${LOG_FILE}") 2>&1

echo "=============================================================="
echo "  🪐 AntigravityWeb Installer (Ubuntu / Debian Server)"
echo "=============================================================="

if [[ -f /etc/os-release ]]; then
  . /etc/os-release
  echo "[1/7] 检测到系统环境: ${PRETTY_NAME:-Linux}"
else
  echo "❌ 无法识别操作系统，建议使用 Debian 12+ 或 Ubuntu 22.04+。" >&2
  exit 1
fi

echo "[2/7] 检查物理内存与 Swap (自动适配 1GB 小内存 VPS)..."
MEM_MB="$(awk '/MemTotal/ {print int($2/1024)}' /proc/meminfo 2>/dev/null || echo 2048)"
SWAP_MB="$(awk '/SwapTotal/ {print int($2/1024)}' /proc/meminfo 2>/dev/null || echo 0)"
FREE_DISK_MB="$(df -m / | awk 'NR==2 {print $4}' 2>/dev/null || echo 5000)"

if [[ "${MEM_MB}" -lt 1800 && "${SWAP_MB}" -lt 512 && "${FREE_DISK_MB}" -gt 3000 ]]; then
  SWAP_FILE="/swapfile_agyweb"
  if [[ ! -f "${SWAP_FILE}" ]]; then
    echo "   ⚡ 检测到内存为 ${MEM_MB}MB 且未配置足够 Swap，正在自动创建 1GB 虚拟内存 (${SWAP_FILE})..."
    (fallocate -l 1G "${SWAP_FILE}" 2>/dev/null || dd if=/dev/zero of="${SWAP_FILE}" bs=1M count=1024 status=none)
    chmod 600 "${SWAP_FILE}"
    mkswap "${SWAP_FILE}" >/dev/null
    swapon "${SWAP_FILE}"
    grep -q "${SWAP_FILE}" /etc/fstab || echo "${SWAP_FILE} none swap sw 0 0" >> /etc/fstab
    echo "   ✅ 1GB Swap 已启用"
  fi
else
  echo "   ✅ 当前内存 ${MEM_MB}MB / Swap ${SWAP_MB}MB，无需额外调整"
fi

echo "[3/7] 安装基础系统依赖 (python3, venv, curl, git, jq, iproute2)..."
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq python3 python3-venv python3-pip curl git jq ca-certificates iproute2 dbus >/dev/null

echo "[4/7] 创建隔离运行账户 (${APP_USER}) 与工作目录..."
if ! id -u "${APP_USER}" >/dev/null 2>&1; then
  useradd -m -s /bin/bash "${APP_USER}"
fi
mkdir -p "/home/${APP_USER}/projects" "${APP_DIR}" "${DATA_DIR}"
chown -R "${APP_USER}:${APP_USER}" "/home/${APP_USER}/projects" "${DATA_DIR}"
chmod 700 "${DATA_DIR}"

echo "[5/7] 部署 AntigravityWeb 应用文件与 Python 虚拟环境..."
SCRIPT_SOURCE_DIR=""
if [[ -n "${BASH_SOURCE[0]:-}" ]]; then
  SCRIPT_SOURCE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" 2>/dev/null && pwd || true)"
fi
if [[ -n "${SCRIPT_SOURCE_DIR}" && -f "${SCRIPT_SOURCE_DIR}/run.py" && -d "${SCRIPT_SOURCE_DIR}/app" ]]; then
  cp -r "${SCRIPT_SOURCE_DIR}/app" "${SCRIPT_SOURCE_DIR}/scripts" "${SCRIPT_SOURCE_DIR}/run.py" "${SCRIPT_SOURCE_DIR}/requirements.txt" "${APP_DIR}/"
  [[ -f "${SCRIPT_SOURCE_DIR}/local_bridge.py" ]] && cp "${SCRIPT_SOURCE_DIR}/local_bridge.py" "${APP_DIR}/"
  [[ -f "${SCRIPT_SOURCE_DIR}/uninstall.sh" ]] && cp "${SCRIPT_SOURCE_DIR}/uninstall.sh" "${APP_DIR}/"
elif [[ -n "${REPO_URL}" ]]; then
  rm -rf "${APP_DIR}/repo_tmp"
  git clone --depth 1 "${REPO_URL}" "${APP_DIR}/repo_tmp"
  cp -r "${APP_DIR}/repo_tmp/"* "${APP_DIR}/"
  rm -rf "${APP_DIR}/repo_tmp"
else
  echo "❌ 未在当前目录找到应用源码，请先进入项目目录运行 sudo bash install.sh，或通过 AGYWEB_REPO_URL 指定 Git 仓库。" >&2
  exit 1
fi

chown -R "${APP_USER}:${APP_USER}" "${APP_DIR}"
su - "${APP_USER}" -c "python3 -m venv '${APP_DIR}/.venv' && '${APP_DIR}/.venv/bin/pip' install --upgrade pip -q && '${APP_DIR}/.venv/bin/pip' install -r '${APP_DIR}/requirements.txt' -q --no-cache-dir"

echo "[6/7] 安装官方 Google Antigravity CLI (agy)..."
if ! su - "${APP_USER}" -c 'export PATH="$HOME/.local/bin:$PATH"; command -v agy >/dev/null 2>&1'; then
  if su - "${APP_USER}" -c 'curl -fsSL https://antigravity.google/cli/install.sh | bash'; then
    echo "   ✅ 官方 agy CLI 安装成功"
  else
    echo "   ⚠️ 自动下载 agy CLI 失败，稍后可在网页终端手动安装或使用 Gemini API Key 模式。"
  fi
else
  echo "   ✅ 检测到 agy CLI 已存在"
fi

echo "[7/7] 检测端口冲突、初始化密钥并注册 systemd 守护服务..."
# Auto-detect port so AntigravityWeb coexists peacefully if ClaudeWeb already occupies 3001!
CHOSEN_PORT="${AGYWEB_PORT:-}"
if [[ -z "${CHOSEN_PORT}" ]]; then
  if [[ -f "${DATA_DIR}/port" ]]; then
    CHOSEN_PORT="$(cat "${DATA_DIR}/port")"
  elif ss -tln 2>/dev/null | grep -qE ':3001\b'; then
    CHOSEN_PORT="3002"
    echo "   ℹ️ 检测到 3001 端口已被占用（如 ClaudeWeb），已自动将 AntigravityWeb 分配至 127.0.0.1:${CHOSEN_PORT}"
  else
    CHOSEN_PORT="3001"
  fi
fi
echo "${CHOSEN_PORT}" > "${DATA_DIR}/port"

INIT_PASSWORD=""
if [[ ! -f "${DATA_DIR}/auth.json" ]]; then
  INIT_PASSWORD="${AGYWEB_PASSWORD:-$(tr -dc 'A-HJ-NP-Za-km-z2-9' </dev/urandom | head -c 14 || true)}"
  su - "${APP_USER}" -c "AGYWEB_DATA_DIR='${DATA_DIR}' '${APP_DIR}/.venv/bin/python' '${APP_DIR}/run.py' --set-password '${INIT_PASSWORD}'" >/dev/null
  echo "${INIT_PASSWORD}" > "${DATA_DIR}/initial_password.txt"
  chown "${APP_USER}:${APP_USER}" "${DATA_DIR}/initial_password.txt"
  chmod 600 "${DATA_DIR}/initial_password.txt"
elif [[ -f "${DATA_DIR}/initial_password.txt" ]]; then
  INIT_PASSWORD="$(cat "${DATA_DIR}/initial_password.txt")"
fi

install -m 755 "${APP_DIR}/scripts/agyweb" /usr/local/bin/agyweb.new
mv -f /usr/local/bin/agyweb.new /usr/local/bin/agyweb

sed "s/3001/${CHOSEN_PORT}/g" "${APP_DIR}/scripts/agyweb.service" > /etc/systemd/system/agyweb.service
systemctl daemon-reload
systemctl enable --now agyweb.service

echo ""
echo "=============================================================="
echo "  🎉 AntigravityWeb 部署完成！"
echo "=============================================================="
echo "  监听地址 : http://127.0.0.1:${CHOSEN_PORT} (仅本机回环，与 ClaudeWeb 零冲突)"
if [[ -n "${INIT_PASSWORD}" ]]; then
  echo "  登录密码 : ${INIT_PASSWORD}"
else
  echo "  登录密码 : (保持原有密码不变，可用 sudo agyweb password --set 重置)"
fi
echo ""
echo "  ▶ 方式 A：通过电脑 SSH 隧道访问："
echo "    ssh -L ${CHOSEN_PORT}:127.0.0.1:${CHOSEN_PORT} root@YOUR_SERVER_IP"
echo "    然后在浏览器打开 http://localhost:${CHOSEN_PORT}"
echo ""
echo "  ▶ 方式 B：配置域名供手机/平板/多设备直接 HTTPS 登录："
echo "    sudo agyweb domain"
echo ""
echo "  ▶ 下一步：登录网页后打开左下角「⚙️ 设置 -> 引擎授权与安全」，"
echo "    使用「Google 账号一键可视化绑定向导」或填入 GEMINI_API_KEY 即可！"
echo "=============================================================="
