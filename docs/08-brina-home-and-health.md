# 08 — BRINA Home (Glance) + Saúde & Watchdog (Beszel + SMART)

Stack do **Passo 1** do roadmap 2027 para o `samsung-server` (Debian 13 headless, 8 GB DDR3), mantendo zero portas expostas na internet pública, zero segredos versionados e **0 bytes adicionados** ao snapshot 22× do pCloud.

## Arquitetura

- **Glance (`glanceapp/glance:v0.8.9@sha256:…`)** — painel único em `127.0.0.1:8181`, exposto apenas via `tailscale serve --https=443`.
  - Cards: **Saúde do Servidor** (polling de `/assets/status.json` a cada 60 s via `health.js` usando apenas `textContent`), **Saúde** (link Beszel `:8490`), **Biblioteca** (BrinaBooks `:8787`, BookOrbit `:8788`, Jellyfin `:8096`), **Infraestrutura** (qBittorrent `:8080`, Samsung, Surface) e bloco **Futuro** comentado.
- **Beszel Hub (`henrygd/beszel:0.21.2@sha256:…`)** — painel de métricas em `127.0.0.1:8090`, exposto via `tailscale serve --https=8490`.
  - Sem SSH (`DISABLE_SSH=true`), sem socket Docker, sem binds em `/srv/dados`.
- **Beszel Agent nativo (`v0.21.2`)** — binário em `/usr/local/libexec/brina-home/beszel-agent`, usuário `brina-beszel-agent`, modo **WebSocket-only** (sem abrir porta `45876`), segredos carregados via `LoadCredential=` (`agent.key`, `agent.token`), `SMART_DEVICES=` vazio.
- **Watchdog (`health.py` + `brina-health.timer`)** — Python stdlib a cada 5 min (`PrivateNetwork=yes`, `RestrictAddressFamilies=AF_UNIX`).
  - Checa `coretemp` (`80/90 °C`), `smartctl -j -a -n standby,3,5` com cache horário (preservando leitura em standby), `statvfs` (`85/95%`), montagem/UUID do `/srv/dados` (`4c9f6700-0ed0-4580-8e8d-cb0e5c272ba7`), snapshots do `brinabooks-backup.timer` e execução completa do `samsung-backup.timer` (`SHA256SUMS` + `.verified` + entrada no journal `Backup complete and verified: <RUN_ID>`).

## Contrato Passo 1 ↔ Passo 2

O watchdog grava atomicamente **`/run/brina-health/public/status.json`** (`schema: 1`, `0755/0644`, `<= 16 KiB`, sanitizado):

```json
{
  "schema": 1,
  "generated_at": "2026-12-25T21:00:00+00:00",
  "healthy": true,
  "cpu_c": 54.0,
  "ssd": {
    "path": "/",
    "mounted": true,
    "total_bytes": 240000000000,
    "free_bytes": 180000000000,
    "used_pct": 25.0,
    "smart": "PASSED"
  },
  "hdd": {
    "path": "/srv/dados",
    "mounted": true,
    "uuid_ok": true,
    "total_bytes": 1000000000000,
    "free_bytes": 620000000000,
    "used_pct": 38.0,
    "smart": "PASSED"
  },
  "backup": {
    "brinabooks_ok": true,
    "brinabooks_latest": "2026-12-25-043501",
    "pcloud_run_id": "2026-12-25-050002",
    "pcloud_verified": true,
    "pcloud_complete": true
  },
  "alerts": []
}
```

Esse mesmo arquivo é consumido pelo **Glance** (`/app/assets/status.json`) e pelo **bot privado no Telegram** (Passo 2).

## Hardening e limites de memória

- `restart: "no"` no Compose; ciclo de vida controlado por `brina-ui@.service` (`Restart=always`, `RestartSec=15s`).
- `read_only: true`, `cap_drop: [ALL]`, `no-new-privileges:true`, `tmpfs /tmp:16m`, binds com `create_host_path: false`, redes bridge separadas.
- Teto total de memória: **576 MiB** (`glance` 128 MiB + `hub` 256 MiB + `agent` 96 MiB + `health.py` 96 MiB).
- `brina-beszel-agent.service` e `brina-health.service` usam `RequiresMountsFor=/srv/dados`, `AssertPathIsMountPoint=/srv/dados`, `BindsTo=srv-dados.mount` e `ExecStartPre=check-mount.sh`. Glance e Beszel Hub permanecem online mesmo se o HDD cair.

## Deploy (Dia 1, fora da janela `04:35–06:15`)

```bash
cd stacks/glance-beszel
./scripts/deploy.sh preflight --dry-run
sudo ./scripts/deploy.sh preflight
sudo ./scripts/deploy.sh install
sudo ./scripts/install-agent.sh
sudo ./scripts/deploy.sh verify

# Criar /etc/brina-home/compose.env, agent.env, health.env (a partir dos exemplos)
sudo systemctl enable --now brina-ui@hub.service

# Configurar admin no Beszel Hub e criar sistema samsung-server via túnel SSH:
# ssh -L 18090:127.0.0.1:8090 usuario@samsung-server
sudoedit /etc/brina-home/agent.key /etc/brina-home/agent.token
sudo chmod 0600 /etc/brina-home/agent.key /etc/brina-home/agent.token

sudo systemctl enable --now brina-beszel-agent.service brina-health.timer brina-ui@glance.service
sudo tailscale serve --bg --https=443 http://127.0.0.1:8181
sudo tailscale serve --bg --https=8490 http://127.0.0.1:8090
```

## Verificação e smoke checks

- `ss -tlnp`: confirmar apenas `127.0.0.1:8181` e `127.0.0.1:8090` (sem `:45876`).
- Acesso via LAN a `:8181`/`:8090` deve falhar; HTTPS na tailnet deve abrir Glance e Beszel.
- `python3 -B -m unittest discover -s stacks/glance-beszel/tests -v`.
- `sudo systemctl start brina-health.service && cat /run/brina-health/public/status.json`.

## Rollback

```bash
sudo tailscale serve --bg --https=8490 off
sudo tailscale serve --bg --https=443 off
sudo systemctl disable --now brina-health.timer brina-beszel-agent.service brina-ui@glance.service brina-ui@hub.service
sudo /opt/brina-home/glance-beszel/scripts/deploy.sh uninstall --keep-data || sudo ./stacks/glance-beszel/scripts/deploy.sh uninstall --keep-data
```

Nunca execute `tailscale serve reset`, `docker compose down -v` ou altere `samsung-backup.*` / `brinabooks-backup.*`.
