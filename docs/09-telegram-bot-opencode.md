# 09 — Bot privado no Telegram + OpenCode Go

Implementação do **Passo 2** do `samsung-server`: bot privado no Telegram para alertas ativos de saúde/backup, consultas somente-leitura de serviços e integração opcional com **OpenCode Go** (`/go <texto>`), sem portas de entrada abertas e sem dependências externas.

## Visão geral da arquitetura

- **Runtime nativo no SSD:** Debian 13 Python 3 stdlib puro (`http.client`, `ssl`, `sqlite3`) em `/opt/brina-telegram-bot/` (root-owned, somente leitura). Zero `pip`, `venv` ou containers Docker.
- **Zero portas de entrada:** `SocketBindDeny=any` e `SystemCallFilter=~listen accept accept4`. Apenas long-polling HTTPS de saída para `api.telegram.org` (e `opencode.ai` quando `/go` estiver ativado).
- **Resiliência a falha do HDD:** **nenhuma** diretiva `RequiresMountsFor=/srv/dados` ou `AssertPathIsMountPoint=/srv/dados` nas units do bot ou de alertas, e `InaccessiblePaths=-/srv -/run/docker.sock -/run/containerd`. Assim, o bot e os alertas continuam funcionando mesmo se `/srv/dados` não montar.
- **Estado enxuto:** SQLite em `/var/lib/brina-telegram-bot/state.db` (`0700` no diretório, `journal_mode=DELETE`, `synchronous=FULL`, retenção de 14 dias, **sem armazenar corpos de mensagem**).

## Contrato Passo 1 ↔ Passo 2

O bot lê o JSON sanitizado produzido pelo Passo 1 em:

```text
/run/brina-health/public/status.json
```

Regras de leitura fail-safe (`commands.py`):
- `schema` deve ser exatamente `1` (inteiro; tolera `schema_version: 1` como fallback).
- Tamanho máximo: `16 KiB` (`16384` bytes).
- Idade máxima: `900` segundos (`15 min`).
- Se o arquivo estiver ausente, ilegível, acima de 16 KiB, com JSON inválido, schema diferente ou desatualizado, os comandos respondem com banner claro de indisponibilidade/desatualização em vez de falhar ou inventar dados.

Campos consumidos (contrato canônico do Passo 1): `schema`, `generated_at`, `healthy`, `alerts`, `cpu_c`, `ssd.{path,mounted,smart,used_pct,total_bytes,free_bytes}`, `hdd.{path,mounted,uuid_ok,smart,used_pct,total_bytes,free_bytes}`, `backup.{brinabooks_ok,brinabooks_latest,pcloud_run_id,pcloud_verified,pcloud_complete}` (e opcionais `ssd.temp_c`, `hdd.temp_c`, `books.snapshot_at`, `torrents.{download_bps,upload_bps}` caso presentes).

## Segurança e autenticação (fail-closed)

- `ALLOWED_TELEGRAM_CHAT_ID` aceita apenas **um único** ID numérico estritamente positivo.
- Somente updates `message` com `chat.type == "private"`, `chat.id == from.id == ALLOWED_TELEGRAM_CHAT_ID` e `from.is_bot == false`.
- Rejeita automaticamente: encaminhamentos (`forward_*`), edições (`edit_date`, `edited_message`), grupos/canais, callbacks (`callback_query`) e anexos (fotos, documentos, áudio, vídeo, stickers, localização, etc.).
- Tráfego não autorizado é **descartado silenciosamente** (sem resposta e sem registrar conteúdo).
- Na inicialização, o bot chama `getWebhookInfo` e **recusa iniciar polling** se houver qualquer webhook configurado.

## Comandos somente-leitura

Todos os comandos usam apenas `systemctl show` allowlisted (`subprocess.run(..., shell=False, timeout=2)`), probes HTTP locais fixos em loopback e o JSON sanitizado do Passo 1:

| Comando | Função |
|---|---|
| `/start`, `/help` | Lista comandos disponíveis |
| `/status` | Estado de `ssh`, `tailscaled`, `jellyfin`, `qbittorrent-nox`, `brinabooks`, timers e endpoints locais (`:8096/health`, `:8080/`, `:8787/`, `:8788/`) |
| `/disco` | SMART, temperatura e espaço livre de SSD e HDD (`/srv/dados`, com fallback `statvfs` em `/` se o watchdog cair) |
| `/backup` | Última tentativa, `run_id`, resultado final, marcador `.verified` separado da publicação remota (`remote_marker`), `cryptcheck` diário/semanal e snapshot do BrinaBooks |
| `/saude` | Temperatura da CPU, SMART SSD/HDD e frescor do watchdog |
| `/livros` | `brinabooks.service`, `brinabooks-backup.timer`, `:8787/`, `:8788/` e `books.snapshot_at` |
| `/torrents` | `qbittorrent-nox.service`, `:8080/` e taxas de download/upload vindas do Passo 1 (sem credenciais WebUI no bot) |

## OpenCode Go (`/go <texto>`)

Desativado por padrão (`OPENCODE_ENABLED=false`). Quando ativado:
- Endpoint fixo HTTPS: `https://opencode.ai/inference/go/openai/v1/chat/completions` (modelo configurável via `OPENCODE_MODEL`, padrão `glm-5.3-flash`).
- Limites rígidos:
  - Entrada máxima: `1536` bytes UTF-8.
  - Saída máxima: `512` tokens (`max_tokens`).
  - Rate limit: `2 req/min`.
  - Cotas diárias (UTC): `20` requisições, `30.000` tokens e **`US$ 0,10`** (`100000` microUSD).
- **Pré-reserva atômica (`BEGIN IMMEDIATE`):** o pior caso estimado é reservado no SQLite **antes** do POST. Em timeout ou erro HTTP, a reserva permanece contabilizada e **não há retry automático** do POST.
- **Filtro de segredos:** prompts contendo padrões de tokens/chaves/senhas são bloqueados antes do envio; respostas passam por redação de segredos. Nenhum estado interno, saída de comando ou log do servidor é enviado à IA.

## Alertas independentes (`brina-alert`)

- `send_alert.py` + `systemd/brina-alert@.service` (`MemoryMax=48M`) funcionam mesmo com `brina-telegram-bot.service` parado.
- CLI: `/usr/local/sbin/brina-alert <evento>` com allowlist:
  `test`, `backup-failed`, `backup-stale`, `backup-ok`, `hdd-missing`, `hdd-smart`, `ssd-smart`, `disk-full`, `cpu-hot`, `health-recovered`, `watchdog-stale`.
- Deduplicação de `30 min` (`1800s`) por evento no SQLite, exceto `test` (sempre envia).
- Drop-in `stacks/brina-telegram-bot/systemd/samsung-backup.service.d/30-brina-telegram.conf`:
  ```ini
  [Unit]
  OnFailure=brina-alert@backup-failed.service
  ```
  Impacto no backup das `05:00`: **0 bytes** (`scripts/backup-to-pcloud.sh` permanece intocado).

## Deploy Day-1 (no `samsung-server`)

1. Preflight:
   ```bash
   python3 --version
   ss -lntup
   ```
2. Criar usuário de sistema e diretórios:
   ```bash
   sudo useradd --system --no-create-home --shell /usr/sbin/nologin brina-telegram
   sudo install -d -o root -g root -m 0755 /opt/brina-telegram-bot
   sudo install -d -o root -g root -m 0700 /etc/brina-telegram-bot
   ```
3. Instalar código, wrapper CLI e units:
   ```bash
   sudo install -o root -g root -m 0644 stacks/brina-telegram-bot/*.py /opt/brina-telegram-bot/
   sudo install -o root -g root -m 0755 stacks/brina-telegram-bot/scripts/brina-alert /usr/local/sbin/brina-alert
   sudo install -o root -g root -m 0644 stacks/brina-telegram-bot/systemd/brina-telegram-bot.service /etc/systemd/system/
   sudo install -o root -g root -m 0644 stacks/brina-telegram-bot/systemd/brina-alert@.service /etc/systemd/system/
   ```
4. Configurar ambiente e segredos (manter `OPENCODE_ENABLED=false` inicialmente):
   ```bash
   sudo install -o root -g root -m 0600 stacks/brina-telegram-bot/.env.example /etc/default/brina-telegram-bot
   sudoedit /etc/default/brina-telegram-bot
   # Criar /etc/brina-telegram-bot/telegram.token e /etc/brina-telegram-bot/opencode.key (chmod 0600, root:root)
   ```
5. Recarregar, habilitar e testar alertas:
   ```bash
   sudo systemctl daemon-reload
   sudo systemctl enable --now brina-telegram-bot.service
   sudo /usr/local/sbin/brina-alert test
   ```
6. Anexar drop-in de falha do backup das 05:00 e testar isoladamente:
   ```bash
   sudo install -d -m 0755 /etc/systemd/system/samsung-backup.service.d
   sudo install -o root -g root -m 0644 stacks/brina-telegram-bot/systemd/samsung-backup.service.d/30-brina-telegram.conf /etc/systemd/system/samsung-backup.service.d/
   sudo systemctl daemon-reload
   sudo systemd-run --property=OnFailure=brina-alert@test.service /usr/bin/false
   ```
7. Ativar OpenCode Go somente após validar modelo (`/v1/models`) e desabilitar saldo automático ("Use Balance") no console.

## Rollback

```bash
sudo rm -f /etc/systemd/system/samsung-backup.service.d/30-brina-telegram.conf
sudo systemctl daemon-reload
sudo systemctl disable --now brina-telegram-bot.service
sudo rm -f /etc/systemd/system/brina-telegram-bot.service /etc/systemd/system/brina-alert@.service /usr/local/sbin/brina-alert
sudo systemctl daemon-reload
# Remoção completa opcional:
# sudo rm -rf /opt/brina-telegram-bot /etc/brina-telegram-bot /etc/default/brina-telegram-bot /var/lib/brina-telegram-bot
# sudo userdel brina-telegram
```

Zero impacto em `/srv/dados`, nos serviços existentes ou nos timers de backup.
