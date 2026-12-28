#!/usr/bin/env bash
# Provisionamento seguro via ADB para Fire TV Stick 4K (BRINAFLIX + Tailscale)
# Uso: ./provision.sh <IP_DO_FIRESTICK[:5555]> [caminho/tailscale-android-universal.apk]

set -euo pipefail

if [[ $# -lt 1 ]]; then
  echo "Uso: $0 <IP_DO_FIRESTICK[:5555]> [caminho/tailscale.apk]" >&2
  exit 1
fi

TARGET="$1"
[[ "$TARGET" == *:* ]] || TARGET="${TARGET}:5555"
APK_PATH="${2:-}"

if ! command -v adb >/dev/null 2>&1; then
  echo "Erro: 'adb' não encontrado no PATH." >&2
  exit 1
fi

echo "==> Conectando ao Fire Stick em ${TARGET}..."
echo "    (Se aparecer um prompt de autorização na TV, aceite com o controle remoto.)"
adb connect "$TARGET"

echo
echo "==> Identificação de hardware"
MODEL="$(adb -s "$TARGET" shell getprop ro.product.model | tr -d '\r')"
SDK="$(adb -s "$TARGET" shell getprop ro.build.version.sdk | tr -d '\r')"
ABI="$(adb -s "$TARGET" shell getprop ro.product.cpu.abilist | tr -d '\r')"
echo "    Modelo : ${MODEL}"
echo "    SDK    : ${SDK}"
echo "    ABI    : ${ABI}"

case "$MODEL" in
  AFTKM|AFTMA08C15)
    echo "    [OK] Modelo compatível com Fire OS 8 / Tailscale atual."
    ;;
  AFTMM)
    echo "    [AVISO] AFTMM (4K 2018 / Fire OS 6) é incompatível com versões atuais do Tailscale!" >&2
    ;;
  *)
    echo "    [INFO] Modelo '${MODEL}' não listado explicitamente — verifique suporte a Fire OS 7+/8."
    ;;
esac

echo
echo "==> Espaço livre em /data (meta: >= 1.5 GB livres)"
adb -s "$TARGET" shell df -h /data

if [[ -n "$APK_PATH" ]]; then
  if [[ ! -f "$APK_PATH" ]]; then
    echo "Erro: APK não encontrado em '${APK_PATH}'." >&2
    exit 1
  fi
  echo
  echo "==> Instalando APK: ${APK_PATH}"
  adb -s "$TARGET" install -r "$APK_PATH"
else
  echo
  echo "==> Nenhum APK informado (pulando instalação do Tailscale)."
  echo "    Baixe o APK Universal oficial em: https://pkgs.tailscale.com/stable/#android"
fi

echo
echo "==> Pacotes de terceiros instalados (resumo Tailscale/Jellyfin)"
adb -s "$TARGET" shell pm list packages -3 | tr -d '\r' | grep -Ei 'tailscale|jellyfin' || echo "    (Nenhum encontrado ainda)"

echo
echo "Próximos passos:"
echo "  1. Abra o Tailscale na TV (./launch.sh ${TARGET} tailscale), autorize a VPN e faça login via QR Code."
echo "  2. Instale o Jellyfin for Android TV pela Amazon Appstore."
echo "  3. Rode ./doctor.sh ${TARGET} para validar armazenamento, VPN e DNS."
echo "  4. Ao finalizar tudo, DESATIVE 'Depuração ADB' nas Opções para desenvolvedores da TV."
