#!/usr/bin/env bash
set -euo pipefail

# Preflight de seguranca para audiobookshelf.service (BRINAAUDIO).
# Falha fechado se o HDD externo nao estiver montado corretamente, se houver
# symlinks inesperados, UID/GID 0 ou permissoes incorretas.

MOUNT_POINT="${ABS_MOUNT_POINT:-/srv/dados}"
EXPECTED_UUID="${EXPECTED_HDD_UUID:-4c9f6700-0ed0-4580-8e8d-cb0e5c272ba7}"
EXPECTED_FSTYPE="${EXPECTED_HDD_FSTYPE:-ext4}"

CONFIG_DIR="${ABS_CONFIG_DIR:-/srv/local/audiobookshelf/config}"
METADATA_DIR="${ABS_METADATA_DIR:-/srv/local/audiobookshelf/metadata}"
AUDIOBOOKS_DIR="${ABS_AUDIOBOOKS_DIR:-/srv/dados/midia/audiolivros}"
PODCASTS_DIR="${ABS_PODCASTS_DIR:-/srv/dados/midia/podcasts}"

die() {
    echo "[audiobookshelf-preflight] ERRO: $*" >&2
    exit 1
}

check_non_root_id() {
    local name="$1"
    local val="$2"
    [[ -n "$val" ]] || die "${name} nao definido."
    [[ "$val" =~ ^[0-9]+$ ]] || die "${name} invalido (nao numerico): ${val}."
    (( val > 0 )) || die "${name} nao pode ser 0 (root)."
}

check_real_dir() {
    local path="$1"
    local label="$2"
    [[ -e "$path" ]] || die "${label} ausente: ${path}."
    [[ ! -L "$path" ]] || die "${label} nao pode ser symlink: ${path}."
    [[ -d "$path" ]] || die "${label} nao e diretorio: ${path}."
    local resolved
    resolved="$(realpath -e -- "$path")"
    [[ "$resolved" == "$path" ]] || die "${label} contem symlink no caminho: ${path} -> ${resolved}."
}

# 1. Validar IDs nao-root
check_non_root_id "ABS_UID" "${ABS_UID:-}"
check_non_root_id "ABS_GID" "${ABS_GID:-}"
check_non_root_id "MEDIA_GID" "${MEDIA_GID:-}"

# 2. Validar montagem, UUID e filesystem do HDD externo
mountpoint -q -- "$MOUNT_POINT" || die "${MOUNT_POINT} nao e um ponto de montagem ativo."

actual_uuid="$(findmnt -rn -o UUID -- "$MOUNT_POINT" || true)"
[[ "$actual_uuid" == "$EXPECTED_UUID" ]] \
    || die "UUID de ${MOUNT_POINT} divergente: esperado=${EXPECTED_UUID}, obtido=${actual_uuid:-vazio}."

actual_fstype="$(findmnt -rn -o FSTYPE -- "$MOUNT_POINT" || true)"
[[ "$actual_fstype" == "$EXPECTED_FSTYPE" ]] \
    || die "FSTYPE de ${MOUNT_POINT} divergente: esperado=${EXPECTED_FSTYPE}, obtido=${actual_fstype:-vazio}."

# 3. Validar diretorios reais sem symlinks no caminho
check_real_dir "$MOUNT_POINT" "mountpoint /srv/dados"
check_real_dir "$CONFIG_DIR" "config dir"
check_real_dir "$METADATA_DIR" "metadata dir"
check_real_dir "$AUDIOBOOKS_DIR" "audiobooks dir"
check_real_dir "$PODCASTS_DIR" "podcasts dir"

# 4. Validar permissoes efetivas do usuario audiobookshelf (ABS_UID:ABS_GID + MEDIA_GID)
run_as_abs() {
    if command -v setpriv >/dev/null 2>&1; then
        setpriv --reuid="$ABS_UID" --regid="$ABS_GID" --groups="$MEDIA_GID" -- "$@"
    elif command -v su >/dev/null 2>&1; then
        su -s /bin/sh "$(id -un "$ABS_UID")" -c "$*"
    else
        die "Nem setpriv nem su disponiveis para validar permissoes."
    fi
}

run_as_abs test -r "$AUDIOBOOKS_DIR" \
    || die "Usuario ${ABS_UID}:${ABS_GID} (grupo ${MEDIA_GID}) sem leitura em ${AUDIOBOOKS_DIR}."
run_as_abs test -x "$AUDIOBOOKS_DIR" \
    || die "Usuario ${ABS_UID}:${ABS_GID} (grupo ${MEDIA_GID}) sem travessia (+x) em ${AUDIOBOOKS_DIR}."

for rw_dir in "$CONFIG_DIR" "$METADATA_DIR" "$PODCASTS_DIR"; do
    run_as_abs test -r "$rw_dir" && run_as_abs test -w "$rw_dir" && run_as_abs test -x "$rw_dir" \
        || die "Usuario ${ABS_UID}:${ABS_GID} (grupo ${MEDIA_GID}) sem rwx em ${rw_dir}."
done

echo "[audiobookshelf-preflight] OK: ${MOUNT_POINT} (${actual_fstype}, ${actual_uuid}), dirs e permissoes validados."
