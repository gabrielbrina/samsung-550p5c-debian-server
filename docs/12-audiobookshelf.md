# 12 — Audiobookshelf (`BRINAAUDIO`)

Servidor de audiolivros e podcasts self-hosted em **`stacks/audiobookshelf/`**, vinculado **apenas ao loopback (`127.0.0.1:13378`)** e exposto exclusivamente na tailnet via Caddy privado:

- **URL privada:** `https://audio.home.gabrielbrina.com.br/`
- **Upstream local:** `http://127.0.0.1:13378`
- **Sem exposição WAN/LAN** e sem Tailscale Funnel.

## Arquitetura e endurecimento

| Item | Valor |
| --- | --- |
| **Imagem** | `ghcr.io/advplyr/audiobookshelf:3.0.1@sha256:e6a5a2e465f65b0aad71d098ef495531aa17ed17d48e09605f084de8f573c835` |
| **Usuário** | `${ABS_UID}:${ABS_GID}` + `group_add: [${MEDIA_GID}]` (não-root; a imagem oficial **não** usa `PUID`/`PGID`) |
| **Ciclo de vida** | `restart: "no"`, gerenciado em primeiro plano por `audiobookshelf.service` |
| **Hardening** | `read_only: true`, `init: true`, `cap_drop: [ALL]`, `no-new-privileges:true`, `tmpfs` em `/tmp` (`128m`) e `/app/client-react/.next/cache` (`64m`) |
| **Limites** | `mem_limit: 512m`, `mem_reservation: 192m`, `cpus: 1.50`, `pids_limit: 192`, `stop_grace_period: 45s` |
| **Logs** | `json-file` (`10m` × `3`) |
| **Healthcheck** | `http://127.0.0.1:13378/healthcheck` |

### Volumes (`create_host_path: false`)

| Host | Container | Modo | Disco |
| --- | --- | --- | --- |
| `/srv/local/audiobookshelf/config` | `/config` | `rw` | SSD |
| `/srv/local/audiobookshelf/metadata` | `/metadata` | `rw` | SSD |
| `/srv/dados/midia/audiolivros` | `/audiobooks` | `ro` | HDD externo (`ext4`, UUID `4c9f6700-0ed0-4580-8e8d-cb0e5c272ba7`) |
| `/srv/dados/midia/podcasts` | `/podcasts` | `rw` | HDD externo |

### Proteção do HDD

`audiobookshelf.service` e `audiobookshelf-backup.service` declaram:

- `RequiresMountsFor=/srv/dados`
- `AssertPathIsMountPoint=/srv/dados`
- `BindsTo=srv-dados.mount`

Além disso, `audiobookshelf-preflight.sh` valida o UUID exato `4c9f6700-0ed0-4580-8e8d-cb0e5c272ba7`, tipo `ext4`, ausência de symlinks em todos os caminhos, rejeição de UID/GID `0` e permissões efetivas (`r-x` em `/audiolivros`, `rwx` em `config`, `metadata` e `/podcasts`).

## Política de podcasts (limite de 5 episódios)

Para manter o uso de disco sob controle no HDD externo, configure cada podcast com:

- `autoDownloadEpisodes: true`
- `autoDownloadSchedule: "0 6,18 * * *"`
- `maxEpisodesToKeep: 5`
- `maxNewEpisodesToDownload: 1`

> **Atenção:** o Audiobookshelf aplica `maxEpisodesToKeep` apenas em downloads automáticos (importações manuais em lote podem ultrapassar o limite). Evite importações manuais em massa; o script `audiobookshelf-backup.py` executa uma auditoria somente leitura e registra avisos caso algum podcast esteja sem limite ou acima de 5 episódios, **sem nunca apagar áudio nem falhar o backup do banco**.

## Pipeline de backup (`04:35` / `04:45` / `05:00`)

| Horário | Unidade | Papel |
| --- | --- | --- |
| `04:35` | `brinabooks-backup.timer` | Backup do BrinaBooks |
| `04:45` | `audiobookshelf-backup.timer` | Backup SQLite online do Audiobookshelf para `/srv/dados/backups/audiobookshelf/latest.zip` |
| `05:00` | `samsung-backup.timer` | Cópia criptografada para o pCloud |

### Allowlist positiva e orçamento de tamanho

`stacks/audiobookshelf/scripts/audiobookshelf-backup.py` usa **allowlist positiva estrita**:

- **Incluído:** apenas `manifest.json`, bancos SQLite de `/config` (copiados via API online backup do SQLite + `PRAGMA integrity_check`) e pequenos arquivos permitidos (`config.json`, `settings.json`, `metadata.json`).
- **Excluído explicitamente:** `/audiobooks/**`, `/podcasts/**`, `/metadata/{cache,streams,transcodes,backups,logs,items,authors}/**`, `*.{mp3,m4a,m4b,flac,ogg,opus,wav,aac,wma,ape,alac}` e arquivos `*-wal`/`*-shm`/`*-journal` ativos.
- **Limites:** alvo `< 4 MiB`, aviso em `12 MiB`, teto rígido **`16 MiB`** por arquivo e limite de descompressão de `256 MiB` no `verify`.
- **Stage fail-closed:** `audiobookshelf-backup.py stage <TEMP_DIR>` recusa arquivos ausentes, symlinks, antigos (`> 36h`), com data futura (`> 5 min`), corrompidos ou acima de `16 MiB`.

## Implantação no `samsung-server` (Dia 1)

1. **Pré-checagem do host:**
   ```bash
   findmnt -rn -o SOURCE,FSTYPE,UUID /srv/dados
   docker version --format '{{.Server.Version}}'   # >= 28.0.0 recomendado
   getent group media
   ```

2. **Criar usuário de sistema e diretórios:**
   ```bash
   sudo useradd --system --no-create-home --shell /usr/sbin/nologin audiobookshelf
   sudo install -d -m 0755 /opt/audiobookshelf
   sudo install -d -m 0750 -o audiobookshelf -g audiobookshelf \
     /srv/local/audiobookshelf/config \
     /srv/local/audiobookshelf/metadata
   sudo install -d -m 0750 -o audiobookshelf -g media /srv/dados/midia/podcasts
   sudo install -d -m 0700 -o root -g root /srv/dados/backups/audiobookshelf
   ```

3. **Instalar arquivos da stack, scripts e units:**
   ```bash
   sudo cp stacks/audiobookshelf/docker-compose.yml /opt/audiobookshelf/
   sudo install -m 0755 stacks/audiobookshelf/scripts/audiobookshelf-preflight.sh /usr/local/sbin/
   sudo install -m 0755 stacks/audiobookshelf/scripts/audiobookshelf-backup.py /usr/local/sbin/
   sudo cp stacks/audiobookshelf/systemd/audiobookshelf.service \
           stacks/audiobookshelf/systemd/audiobookshelf-backup.service \
           stacks/audiobookshelf/systemd/audiobookshelf-backup.timer \
           /etc/systemd/system/
   ```

4. **Configurar `/etc/default/audiobookshelf` (`0600`):**
   ```bash
   sudo cp stacks/audiobookshelf/.env.example /etc/default/audiobookshelf
   sudo chmod 0600 /etc/default/audiobookshelf
   # Preencha ABS_UID, ABS_GID e MEDIA_GID reais com:
   #   id -u audiobookshelf && id -g audiobookshelf && getent group media | cut -d: -f3
   ```

5. **Validar e subir o serviço:**
   ```bash
   sudo docker compose --env-file /etc/default/audiobookshelf -f /opt/audiobookshelf/docker-compose.yml config --quiet
   sudo systemctl daemon-reload
   sudo systemctl enable --now audiobookshelf.service
   ```

6. **Configuração inicial segura (via túnel SSH):**
   ```bash
   ssh -L 13378:127.0.0.1:13378 usuario@100.90.66.39
   ```
   Abra `http://127.0.0.1:13378`, crie a conta admin, configure as bibliotecas **Audiolivros** (`/audiobooks`) e **Podcasts** (`/podcasts`) com `maxEpisodesToKeep: 5`.

7. **Rota privada HTTPS no Caddy (`audio.home.gabrielbrina.com.br`):**
   No `stacks/caddy-private/Caddyfile` (arquivo compartilhado, editado separadamente), adicione o matcher para `audio.home.gabrielbrina.com.br` apontando para `127.0.0.1:13378` e recarregue `caddy-private.service`. Após isso, acesse `https://audio.home.gabrielbrina.com.br/`.

8. **Testar e habilitar o timer de backup:**
   ```bash
   sudo systemctl start audiobookshelf-backup.service
   sudo /usr/local/sbin/audiobookshelf-backup.py verify
   sudo systemctl enable --now audiobookshelf-backup.timer
   ```

9. **Integração com `scripts/backup-to-pcloud.sh` (separada):**
   O `backup-to-pcloud.sh` não varre `/srv/dados/backups/` automaticamente. Para incluir o Audiobookshelf no snapshot das `05:00`, chame `/usr/local/sbin/audiobookshelf-backup.py stage "$TEMP_DIR"` antes da checagem de symlinks do staging.

## Verificação rápida

```bash
systemctl status audiobookshelf.service audiobookshelf-backup.timer --no-pager
ss -ltnp | grep ':13378'
curl -fsS http://127.0.0.1:13378/healthcheck
```

## Rollback

```bash
sudo systemctl disable --now audiobookshelf-backup.timer audiobookshelf.service
sudo docker compose --env-file /etc/default/audiobookshelf -f /opt/audiobookshelf/docker-compose.yml down --timeout 45
sudo rm -f /etc/systemd/system/audiobookshelf.service \
           /etc/systemd/system/audiobookshelf-backup.service \
           /etc/systemd/system/audiobookshelf-backup.timer
sudo systemctl daemon-reload
```

Preserve `/srv/local/audiobookshelf/{config,metadata}`, `/srv/dados/midia/{audiolivros,podcasts}` e `/srv/dados/backups/audiobookshelf` (nunca use `docker compose down -v`).
