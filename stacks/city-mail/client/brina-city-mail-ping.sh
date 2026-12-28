#!/usr/bin/env bash
set -eu

host=${CITY_MAIL_HOST:-samsung-server.tailnet}
user=${CITY_MAIL_USER:-brina-mail}
target=${CITY_MAIL_TARGET:-}
timeout=${CITY_MAIL_CONNECT_TIMEOUT:-8}

case "$target" in
    surface|thinkpad) ;;
    *) echo "Correio: CITY_MAIL_TARGET deve ser surface ou thinkpad." >&2; exit 2 ;;
esac
if [[ ! $timeout =~ ^[1-9][0-9]*$ || ! $host =~ ^[a-zA-Z0-9][a-zA-Z0-9.:-]*$ ||
      ! $user =~ ^[a-zA-Z0-9_][a-zA-Z0-9_-]*$ ]]; then
    echo "Correio: configuração SSH inválida." >&2
    exit 2
fi

options=(-n -T -S none -o BatchMode=yes -o StrictHostKeyChecking=accept-new
         -o "ConnectTimeout=$timeout" -o ConnectionAttempts=1 -o ClearAllForwardings=yes)
if [[ -n ${CITY_MAIL_SSH_KEY:-} ]]; then
    options+=(-o IdentitiesOnly=yes -i "$CITY_MAIL_SSH_KEY")
fi

if ssh "${options[@]}" "$user@$host" "deliver $target" 2>/dev/null; then
    exit 0
else
    status=$?
    echo "Correio indisponível. Nova tentativa no próximo login." >&2
    if [[ ${CITY_MAIL_STRICT:-0} == 1 ]]; then
        exit "$status"
    fi
    exit 0
fi
