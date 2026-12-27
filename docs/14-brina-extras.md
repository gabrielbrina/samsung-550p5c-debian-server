# 14 — BRINA Extras (`stacks/brina-extras/`)

Cinco utilitários ultra-leves adicionados ao `samsung-server`, todos em **loopback (`127.0.0.1`)**, com endurecimento padrão (`restart: "no"`, `init: true`, `cap_drop: [ALL]`, `no-new-privileges:true`, rotação `json-file` `5m × 3`), gerenciados por `systemd` e expostos apenas via Tailscale pelo Caddy wildcard HTTPS.

## Serviços e portas

| Serviço | Imagem oficial | Loopback | Teto RAM | Subdomínio privado | Armazenamento |
|---|---|---|---|---|---|
| **Readeck** | `codeberg.org/readeck/readeck:latest` | `127.0.0.1:8182` | `192m` | `save.home.gabrielbrina.com.br` | `/srv/local/readeck/data` (rw) |
| **Copyparty** | `copyparty/min:latest` | `127.0.0.1:3923` | `192m` | `files.home.gabrielbrina.com.br` | `/srv/dados/{midia/filmes,midia/series,compartilhado/telegram,compartilhado/kindle}` (ro) |
| **SilverBullet** | `ghcr.io/silverbulletmd/silverbullet:latest-slim` | `127.0.0.1:3000` | `192m` | `notes.home.gabrielbrina.com.br` | `/srv/local/silverbullet/space` (rw) |
| **BentoPDF** | `ghcr.io/alam00000/bentopdf-simple:latest` | `127.0.0.1:8183` | `96m` | `pdf.home.gabrielbrina.com.br` | `read_only: true` + `tmpfs` |
| **ezBookkeeping** | `mayswind/ezbookkeeping:latest` | `127.0.0.1:8184` | `128m` | `money.home.gabrielbrina.com.br` | `/srv/local/ezbookkeeping/{storage,data}` (rw) |

**Teto total de memória:** `800 MiB`.

### Notas sobre imagens escolhidas

- **BentoPDF:** usa `ghcr.io/alam00000/bentopdf-simple:latest` (edição gratuita self-hosted; `bentopdf:latest` é a build comercial).
- **SilverBullet:** usa `latest-slim` (sem Chromium embutido, economizando RAM e disco).
- **Copyparty:** usa `copyparty/min:latest` (sem dependências pesadas de mídia/transcoding) e `copyparty.conf` com `no-thumb` e `no-db-adv` para não gerar thumbnails nem indexar árvores grandes do HDD.

## Segurança e invariantes

- **Zero exposição WAN/LAN:** todos os binds usam `127.0.0.1`. O acesso acontece exclusivamente via Caddy (`bind 100.90.66.39`).
- **Zero segredos no git:** `EBK_SECURITY_SECRET_KEY` fica apenas em `/etc/default/brina-extras` (`0600`).
- **Proteção do HDD:** `brina-extras-copyparty.service` usa `RequiresMountsFor=/srv/dados`, `AssertPathIsMountPoint=/srv/dados` e `BindsTo=srv-dados.mount`. Todos os mounts do Copyparty são somente leitura (`:ro`) com `create_host_path: false`.

## Deploy no `samsung-server`

```bash
# 1. Diretórios locais (SSD) e instalação dos arquivos
sudo install -d -m 0755 /opt/brina-extras
sudo install -d -m 0750 /srv/local/readeck/data \
  /srv/local/silverbullet/space \
  /srv/local/ezbookkeeping/storage \
  /srv/local/ezbookkeeping/data

sudo cp stacks/brina-extras/docker-compose.yml /opt/brina-extras/
sudo cp stacks/brina-extras/copyparty.conf /opt/brina-extras/
sudo cp stacks/brina-extras/systemd/*.service /etc/systemd/system/

# 2. Arquivo de ambiente com chave gerada no host
sudo cp stacks/brina-extras/.env.example /etc/default/brina-extras
sudo chmod 0600 /etc/default/brina-extras
openssl rand -base64 32
# Edite /etc/default/brina-extras e substitua EBK_SECURITY_SECRET_KEY

# 3. Validar compose e habilitar units
docker compose --env-file /etc/default/brina-extras -f /opt/brina-extras/docker-compose.yml config --quiet
sudo systemctl daemon-reload
sudo systemctl enable --now \
  brina-extras@readeck.service \
  brina-extras-copyparty.service \
  brina-extras@silverbullet.service \
  brina-extras@bentopdf.service \
  brina-extras@ezbookkeeping.service
```

Após subir, recarregue o `caddy-private` e o `glance` para ativar as 5 novas rotas HTTPS e os links no `BRINA Home`.

## Verificação rápida

```bash
systemctl status 'brina-extras@*' brina-extras-copyparty.service --no-pager
ss -ltnp | grep -E ':(3000|3923|8182|8183|8184)\b'
```
