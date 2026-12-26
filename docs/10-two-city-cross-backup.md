# 10 — Backup Cruzado Entre Cidades (Samsung ↔ Surface Pro 4)

Guia operacional da **Fase 3** do [roadmap 2027](07-roadmap-2027.md): backup criptografado bidirecional nativo (`restic` >= `0.18.0`, repository format `2`) entre o `samsung-server` (Debian 13) e o **Surface Pro 4** em outra cidade, exclusivamente via **Tailscale IPv4 + SFTP dedicado** — sem Docker, sem painel web e sem novas portas expostas na internet.

> Todos os arquivos executáveis, templates, drop-ins systemd e testes offline ficam em [`stacks/two-city-backup/`](../stacks/two-city-backup/).

---

## 1. Arquitetura e Separação de Repositórios

| Fluxo | Conta remota (mínimo privilégio) | Diretório do repositório | Tag |
|---|---|---|---|
| **Samsung → Surface Pro 4** | `restic-samsung` | `/srv/offsite/samsung/` (no Surface) | `samsung-essential` |
| **Surface Pro 4 → Samsung** | `restic-surface` | `/srv/dados/offsite/surface/` (no Samsung) | `surface-essential` |

**Invariantes de segurança:**
- Senha `restic`, par de chaves **Ed25519**, `authorized_keys` (`/etc/ssh/two-city/authorized_keys`, separado de `~/.ssh/authorized_keys`) e `repository.id` **distintos** para cada sentido.
- Transporte dedicado via `two-city-sftp.socket` (escutando **somente** o IPv4 do Tailscale na porta `2222`, nunca `0.0.0.0` ou `[::]`) + `two-city-sftp@.service` (`sshd -i`).
- `ForceCommand /usr/local/sbin/two-city-receive <repo-dir>` aceita **apenas** SFTP (`internal-sftp` / `sftp-server`), rejeitando shells, `scp`, `rsync`, symlinks e travessia de diretório.
- Zero segredos neste repositório: apenas templates `*.example`. Valores reais ficam em `/etc/two-city-backup/` (`0700`, arquivos `0600`, `root:root`).

---

## 2. Agenda (`America/Sao_Paulo`) e Blackout

Todos os timers usam `RandomizedDelaySec=5min`, `AccuracySec=1min` e `Persistent=true`, respeitando **blackout estrito** ao redor de `04:35` (`brinabooks-backup.timer`) e `05:00` (`samsung-backup.timer`):

| Host | Backup diário | Verificação domingo (`restic check --read-data` + restore amostra) | Retenção domingo (`forget --prune`) |
|---|---|---|---|
| **Samsung** | `08:00` | `12:00` | `16:00` |
| **Surface Pro 4** | `10:00` | `14:00` | `18:00` |

> O comando `two-city retain` **recusa executar** se o último `verify` tiver falhado ou estiver mais antigo que `MAX_VERIFY_AGE_HOURS` (`24h` por padrão).

---

## 3. Proteção do Disco e Isolamento Contra Inflação 22× no pCloud

1. **Guardas de montagem no Samsung (`/srv/dados`, UUID `4c9f6700-0ed0-4580-8e8d-cb0e5c272ba7`):**
   - Drop-ins `20-dados.conf` aplicam `RequiresMountsFor=/srv/dados`, `AssertPathIsMountPoint=/srv/dados` e `BindsTo=srv-dados.mount` em `two-city@.service`, `two-city-sftp.socket` e `two-city-sftp@.service`.
   - `two-city-preflight` valida `mountpoint -q /srv/dados`, o UUID do HDD e rejeita qualquer componente symlink.
2. **Zero inflação no pCloud (`scripts/backup-to-pcloud.sh`):**
   - O `backup-to-pcloud.sh` (ver [doc 04](04-encrypted-pcloud-backups.md)) já envia apenas `/srv/dados/backups/staging/<RUN_ID>/`.
   - Para reforçar a barreira física e lógica **sem editar diretamente outros docs/scripts neste branch**, esta stack inclui:
     - [`stacks/two-city-backup/integration/pcloud-isolation.patch`](../stacks/two-city-backup/integration/pcloud-isolation.patch) — adiciona `assert_pcloud_source_isolated()`, garantindo que `BACKUP_ROOT` seja exatamente `/srv/dados/backups`, sem bind mounts aninhados e sem sobreposição com `/srv/dados/offsite`, `/srv/dados/two-city-work`, `/srv/offsite`, `/srv/two-city-jail`, `/var/cache/two-city`, `/var/lib/two-city`, `/root/.cache/restic` ou `/etc/two-city-backup`.
     - [`stacks/two-city-backup/systemd/samsung/samsung-backup.service.d/30-two-city-isolation.conf`](../stacks/two-city-backup/systemd/samsung/samsung-backup.service.d/30-two-city-isolation.conf) — aplica `InaccessiblePaths=` para os mesmos caminhos no `samsung-backup.service`.

---

## 4. Deploy Dia 1 (Passo a Passo)

1. **Pré-requisitos nos dois hosts** (Debian 13 / trixie):
   ```bash
   sudo apt update && sudo apt install -y restic openssh-server openssh-client python3 sqlite3 postgresql-client util-linux coreutils
   restic version   # >= 0.18.0
   ```
2. **Criar usuários dedicados de recepção:**
   - No **Surface Pro 4**: `sudo useradd --system --home-dir /srv/offsite/samsung --shell /usr/sbin/nologin restic-samsung`
   - No **Samsung**: `sudo useradd --system --home-dir /srv/dados/offsite/surface --shell /usr/sbin/nologin restic-surface`
3. **Preparar diretórios e templates (não inicializa repo nem habilita timers):**
   ```bash
   cd stacks/two-city-backup
   sudo ./scripts/install.sh samsung --prepare   # no Samsung
   sudo ./scripts/install.sh surface --prepare   # no Surface Pro 4
   ```
4. **Preencher segredos e configurações locais (zero `CHANGE_ME_*`):**
   - `/etc/two-city-backup/backup.env` (`0600`)
   - `/etc/two-city-backup/repository.password` (`0600`, senha forte única por sentido — **registre uma cópia offline no cofre de senhas**)
   - `/etc/two-city-backup/id_ed25519` (`0600`) e `ssh_host_ed25519_key` (`0600`)
   - `/etc/two-city-backup/known_hosts`, `ssh_config`, `sshd_config`, `files` (`0600`)
   - `/etc/ssh/two-city/authorized_keys` (`0644`, `root:root`)
   - Aplicar o snippet de grants do Tailscale (`config/tailscale-grants.hujson.example`) liberando somente `tcp:2222` entre os dois nós.
5. **Instalar scripts e units systemd:**
   ```bash
   sudo ./scripts/install.sh samsung --install   # no Samsung
   sudo ./scripts/install.sh surface --install   # no Surface Pro 4
   sudo systemctl enable --now two-city-sftp.socket
   ```
6. **Validar pCloud antes do primeiro envio (Samsung):**
   ```bash
   # Opcional: aplicar o patch de isolamento no backup-to-pcloud.sh
   sudo /usr/local/sbin/backup-to-pcloud.sh --dry-run
   ```
7. **Preflight, inicialização e primeiro ciclo completo manual (nos dois hosts, um por vez):**
   ```bash
   sudo /usr/local/sbin/two-city preflight
   sudo /usr/local/sbin/two-city init
   sudo systemctl start two-city@backup.service
   sudo systemctl start two-city@verify.service
   sudo /usr/local/sbin/two-city status
   ```
8. **Somente após `Result=success` nos dois lados**, habilitar os 6 timers:
   ```bash
   sudo systemctl enable --now two-city-backup.timer two-city-verify.timer two-city-retain.timer
   systemctl list-timers 'two-city-*.timer'
   ```
9. **Conferir o próximo ciclo das `05:00` do pCloud:** confirmar `cryptcheck` OK, `.verified` presente e zero payload de `/srv/dados/offsite` no pCloud.

---

## 5. Restauração de Emergência

Sempre restaure em um diretório temporário vazio e privado (`0700`):

```bash
RESTORE_DIR="$(sudo mktemp -d)"
sudo chmod 700 "$RESTORE_DIR"
sudo /usr/local/sbin/two-city restore latest "$RESTORE_DIR"
sudo python3 /usr/local/sbin/verify-restore.py --root "$RESTORE_DIR" --role samsung   # ou surface
```

> **Regra MyAnonamouse (MAM):** nunca inicie uma segunda instância do `qbittorrent-nox` contra a conta MAM durante testes de restore.

---

## 6. Rollback Seguro

O rollback **preserva** repositórios criptografados, senhas, `repository.id` e snapshots do pCloud:

```bash
sudo ./stacks/two-city-backup/scripts/install.sh samsung --rollback   # ou surface
```

Depois, remova apenas os grants `tcp:2222` adicionados à política do Tailscale.

---

## 7. Testes Offline

```bash
cd stacks/two-city-backup
bash tests/test-engine.sh
bash tests/test-restore.sh
bash tests/test-pcloud-isolation.sh
bash tests/test-security.sh
python3 tests/test-schedule.py
```
