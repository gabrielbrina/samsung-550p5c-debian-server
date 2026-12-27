# 13 — Domínio Privado HTTPS com Caddy + Cloudflare DNS-01

URLs HTTPS amigáveis em `home.gabrielbrina.com.br` e `*.home.gabrielbrina.com.br` terminadas **exclusivamente no IP Tailscale** (`100.90.66.39:443`), com certificado wildcard via **Cloudflare DNS-01**, **sem porta 80** e **sem exposição na WAN**.

## Rotas configuradas

| URL privada | Upstream no `samsung-server` | Serviço |
| --- | --- | --- |
| `https://home.gabrielbrina.com.br` | `127.0.0.1:8181` | Glance (BRINA Home) |
| `https://health.home.gabrielbrina.com.br` | `127.0.0.1:8090` | Beszel Hub |
| `https://watch.home.gabrielbrina.com.br` | `127.0.0.1:5000` | ChangeDetection.io |
| `https://box.home.gabrielbrina.com.br` | `127.0.0.1:7745` | Homebox |
| `https://books.home.gabrielbrina.com.br` | `100.90.66.39:8787` | BrinaBooks |
| `https://read.home.gabrielbrina.com.br` | `100.90.66.39:8788` | BookOrbit |
| `https://flix.home.gabrielbrina.com.br` | `127.0.0.1:8096` | Jellyfin (BRINAFLIX) |
| `https://torrents.home.gabrielbrina.com.br` | `127.0.0.1:8080` | qBittorrent |

Qualquer outro subdomínio responde `404`.

## Arquivos da stack

- `stacks/caddy-private/Dockerfile` — build multi-stage oficial (`caddy:2.9-builder` + `xcaddy` com `github.com/caddy-dns/cloudflare` -> `caddy:2.9-alpine`).
- `stacks/caddy-private/Caddyfile` — `auto_https disable_redirects`, `admin off`, `bind 100.90.66.39` e bloco wildcard único.
- `stacks/caddy-private/docker-compose.yml` — `restart: "no"`, `network_mode: host`, `read_only: true`, `cap_drop: [ALL]`, `cap_add: [NET_BIND_SERVICE]`, `no-new-privileges:true`, limites `128m` / `0.50` CPU / `64` PIDs.
- `stacks/caddy-private/.env.example` — modelo para `/etc/default/caddy-private` (`0600`).
- `stacks/caddy-private/systemd/caddy-private.service` — unidade systemd em primeiro plano após `docker.service` e `tailscaled.service`.

## Pré-requisitos no Cloudflare

1. **Registros DNS (somente DNS / nuvem cinza):**
   - Tipo: `A`, Nome: `home`, Conteúdo: `100.90.66.39`, Proxy status: **DNS only** (nunca proxied)
   - Tipo: `A`, Nome: `*.home`, Conteúdo: `100.90.66.39`, Proxy status: **DNS only** (nunca proxied)
2. **Token de API com escopo mínimo:**
   - Permissão: `Zone -> DNS -> Edit`
   - Recurso: apenas a zona `gabrielbrina.com.br`

## Implantação no `samsung-server`

1. **Liberar a porta 443 no Tailscale Serve antes de subir o Caddy:**
   ```bash
   sudo tailscale serve --bg --https=443 off
   ```
   Sem isso, o Caddy não consegue fazer bind em `100.90.66.39:443`.

2. **Preparar diretórios e copiar a stack:**
   ```bash
   sudo install -d -m 0755 /opt/caddy-private
   sudo install -d -m 0700 /var/lib/caddy-private/data /var/lib/caddy-private/config
   sudo cp -r stacks/caddy-private/* /opt/caddy-private/
   sudo cp /opt/caddy-private/systemd/caddy-private.service /etc/systemd/system/
   ```

3. **Configurar o segredo fora do Git:**
   ```bash
   sudo install -m 0600 -o root -g root /dev/null /etc/default/caddy-private
   sudo tee /etc/default/caddy-private >/dev/null <<'EOF'
   CF_API_TOKEN=COLE_SEU_TOKEN_AQUI
   EOF
   ```

4. **Construir a imagem local e validar a configuração:**
   ```bash
   cd /opt/caddy-private
   sudo docker compose --env-file /etc/default/caddy-private build
   sudo docker compose --env-file /etc/default/caddy-private config --quiet
   ```

5. **Ativar e iniciar o serviço:**
   ```bash
   sudo systemctl daemon-reload
   sudo systemctl enable --now caddy-private.service
   sudo systemctl status caddy-private.service --no-pager
   ```

6. **Validar do seu cliente na tailnet:**
   ```bash
   sudo ss -tlnp | grep -E ':(80|443)\b'   # deve mostrar apenas 100.90.66.39:443 (sem porta 80)
   curl -I https://home.gabrielbrina.com.br
   curl -I https://nonexistent.home.gabrielbrina.com.br   # deve retornar 404
   ```

## Rollback

```bash
sudo systemctl disable --now caddy-private.service
# Restaure a rota anterior do Tailscale Serve, se desejar:
sudo tailscale serve --bg --https=443 http://127.0.0.1:8181
```

Mantenha `/var/lib/caddy-private/` e `/etc/default/caddy-private` caso pretenda reativar depois (evita reemissão desnecessária de certificados).
