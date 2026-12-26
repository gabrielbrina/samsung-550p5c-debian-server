# brina-telegram-bot

Bot privado no Telegram (Python 3 stdlib puro, zero `pip`, zero `venv`, zero Docker) para consultas somente-leitura do `samsung-server`, alertas independentes de saúde/backup e chat opcional com o **OpenCode Go** (`/go <texto>`).

Consulte a documentação completa de arquitetura, deploy Day-1 e rollback em [../../docs/09-telegram-bot-opencode.md](../../docs/09-telegram-bot-opencode.md).

## Estrutura

- `bot.py` — daemon de long-polling fail-closed (`getWebhookInfo` bloqueia polling se houver webhook ativo).
- `config.py` — validação estrita de ambiente e `LoadCredential`.
- `telegram_api.py` — cliente HTTPS mínimo (`http.client` + `ssl`) e autorização fail-closed.
- `commands.py` — comandos somente-leitura (`/start`, `/help`, `/status`, `/disco`, `/backup`, `/saude`, `/livros`, `/torrents`) + leitura do JSON sanitizado do Passo 1 (`/run/brina-health/public/status.json`).
- `opencode_go.py` — cliente OpenCode Go (`OPENCODE_ENABLED=false` por padrão) com pré-reserva atômica em SQLite (`BEGIN IMMEDIATE`) e filtro de segredos.
- `state.py` — estado SQLite (`journal_mode=DELETE`, `synchronous=FULL`, retenção de 14 dias, zero corpos de mensagem).
- `send_alert.py` — emissor oneshot independente (funciona mesmo com o daemon parado; dedup de 30 min exceto `test`).
- `scripts/brina-alert` — wrapper CLI para `/usr/local/sbin/brina-alert <evento>`.
- `scripts/verify.sh` — suíte offline de verificação (`py_compile`, `unittest`, `bash -n`, `shellcheck`, `systemd-analyze`, `git diff --check`, varredura de segredos).
- `systemd/` — units endurecidas (`brina-telegram-bot.service`, `brina-alert@.service`) e drop-in `samsung-backup.service.d/30-brina-telegram.conf`.

## Verificação offline

```bash
bash stacks/brina-telegram-bot/scripts/verify.sh
```
