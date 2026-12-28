#!/usr/bin/env bash
# Diagnóstico rápido via ADB para Fire TV Stick 4K (BRINAFLIX + Tailscale)
# Uso: ./doctor.sh <IP_DO_FIRESTICK[:5555]>

set -euo pipefail

if [[ $# -lt 1 ]]; then
  echo "Uso: $0 <IP_DO_FIRESTICK[:5555]>" >&2
  exit 1
fi

TARGET="$1"
[[ "$TARGET" == *:* ]] || TARGET="${TARGET}:5555"

if ! command -v adb >/dev/null 2>&1; then
  echo "Erro: 'adb' não encontrado no PATH." >&2
  exit 1
fi

adb connect "$TARGET" >/dev/null

echo "=== BRINAFLIX Fire Stick Doctor (${TARGET}) ==="

MODEL="$(adb -s "$TARGET" shell getprop ro.product.model | tr -d '\r')"
SDK="$(adb -s "$TARGET" shell getprop ro.build.version.sdk | tr -d '\r')"
echo "[HW]  Modelo=${MODEL}  SDK=${SDK}"

echo
echo "[DISK] /data:"
adb -s "$TARGET" shell df -h /data

AVAIL_KB="$(adb -s "$TARGET" shell df /data | awk 'NR==2 {print $4}' | tr -d '\r')"
if [[ "$AVAIL_KB" =~ ^[0-9]+$ ]]; then
  AVAIL_MB=$((AVAIL_KB / 1024))
  if (( AVAIL_MB < 1536 )); then
    echo "      [AVISO] Apenas ${AVAIL_MB} MiB livres (< 1536 MiB recomendados)."
  else
    echo "      [OK] ${AVAIL_MB} MiB livres."
  fi
fi

echo
echo "[APPS] Tailscale / Jellyfin:"
adb -s "$TARGET" shell pm list packages -3 | tr -d '\r' | grep -Ei 'tailscale|jellyfin' || echo "      [FALTA] Nenhum pacote Tailscale/Jellyfin encontrado."

echo
echo "[VPN] Interface tun:"
if adb -s "$TARGET" shell ip addr show 2>/dev/null | grep -q 'tun0'; then
  adb -s "$TARGET" shell ip -4 addr show tun0 2>/dev/null | tr -d '\r' || true
else
  echo "      [AVISO] Interface tun0 não detectada (Tailscale desconectado?)."
fi

echo
echo "[DNS] Resolução de flix.home.gabrielbrina.com.br (esperado: 100.90.66.39):"
adb -s "$TARGET" shell "getprop net.dns1; getprop net.dns2" | tr -d '\r' | sed 's/^/      DNS: /'
adb -s "$TARGET" shell "ping -c 1 -W 3 flix.home.gabrielbrina.com.br" 2>&1 | head -n 3 | tr -d '\r' || true

echo
echo "[DICA] No samsung-server, durante o streaming, valide conexão direta com:"
echo "       tailscale ping firestick-sala && tailscale status"
