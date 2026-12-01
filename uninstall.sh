#!/usr/bin/env bash
# AntigravityWeb One-Click Uninstaller
# Usage: sudo bash uninstall.sh [-y] [--delete-projects]
set -euo pipefail

if [[ "${EUID}" -ne 0 ]]; then
  echo "❌ 请以 root 身份或使用 sudo 运行卸载脚本：" >&2
  echo "   sudo bash uninstall.sh" >&2
  exit 1
fi

if [[ -x /usr/local/bin/agyweb ]]; then
  exec /usr/local/bin/agyweb uninstall "$@"
fi

# Fallback cleanup if /usr/local/bin/agyweb was already deleted or partially installed
systemctl disable --now agyweb 2>/dev/null || true
systemctl disable --now cloudflared-agyweb 2>/dev/null || true
rm -f /etc/systemd/system/agyweb.service /etc/systemd/system/cloudflared-agyweb.service
systemctl daemon-reload
pkill -u agyweb 2>/dev/null || true

if [[ -f /swapfile_agyweb ]]; then
  swapoff /swapfile_agyweb 2>/dev/null || true
  sed -i '\|/swapfile_agyweb|d' /etc/fstab 2>/dev/null || true
  rm -f /swapfile_agyweb
fi

rm -rf /opt/agyweb /var/lib/agyweb /var/log/agyweb /usr/local/bin/agyweb

DEL_PROJ="false"
for arg in "$@"; do
  [[ "${arg}" == "--delete-projects" ]] && DEL_PROJ="true"
done

if [[ "${DEL_PROJ}" == "true" ]]; then
  userdel -r agyweb 2>/dev/null || rm -rf /home/agyweb
  echo "🗑️ 已彻底卸载 AntigravityWeb 及 /home/agyweb/projects 目录。"
else
  rm -rf /home/agyweb/.local /home/agyweb/.gemini /home/agyweb/.cache 2>/dev/null || true
  echo "✅ 已彻底卸载 AntigravityWeb（保留了 /home/agyweb/projects 目录）。"
fi
