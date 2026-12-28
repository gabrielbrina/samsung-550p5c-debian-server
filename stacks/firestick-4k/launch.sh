#!/usr/bin/env bash
# Atalhos ADB práticos para o Fire TV Stick 4K (BRINAFLIX)
# Uso:
#   ./launch.sh <IP[:5555]> tailscale   # Abre o app Tailscale
#   ./launch.sh <IP[:5555]> jellyfin    # Abre o app Jellyfin Android TV
#   ./launch.sh <IP[:5555]> type-url    # Digita https://flix.home.gabrielbrina.com.br/ no campo focado
#   ./launch.sh <IP[:5555]> ok          # Envia DPAD_CENTER (keyevent 23) para confirmar diálogos

set -euo pipefail

if [[ $# -lt 2 ]]; then
  echo "Uso: $0 <IP[:5555]> <tailscale|jellyfin|type-url|ok>" >&2
  exit 1
fi

TARGET="$1"
ACTION="$2"
[[ "$TARGET" == *:* ]] || TARGET="${TARGET}:5555"

adb connect "$TARGET" >/dev/null

case "$ACTION" in
  tailscale)
    adb -s "$TARGET" shell monkey -p com.tailscale.ipn -c android.intent.category.LAUNCHER 1 >/dev/null
    echo "Tailscale aberto em ${TARGET}."
    ;;
  jellyfin)
    adb -s "$TARGET" shell monkey -p org.jellyfin.androidtv -c android.intent.category.LEANBACK_LAUNCHER 1 >/dev/null \
      || adb -s "$TARGET" shell monkey -p org.jellyfin.androidtv -c android.intent.category.LAUNCHER 1 >/dev/null
    echo "Jellyfin aberto em ${TARGET}."
    ;;
  type-url)
    adb -s "$TARGET" shell input text "https://flix.home.gabrielbrina.com.br/"
    echo "URL digitada no campo focado."
    ;;
  ok)
    adb -s "$TARGET" shell input keyevent 23
    echo "DPAD_CENTER (keyevent 23) enviado."
    ;;
  *)
    echo "Ação inválida: ${ACTION}. Use: tailscale | jellyfin | type-url | ok" >&2
    exit 1
    ;;
esac
