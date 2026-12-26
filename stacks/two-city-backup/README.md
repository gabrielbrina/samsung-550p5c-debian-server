# `stacks/two-city-backup` — Backup cruzado entre cidades (Samsung ↔ Surface Pro 4)

Implementação nativa (sem Docker, zero portas web, zero portas WAN novas) de backup criptografado bidirecional usando `restic` (>= `0.18.0`, repository format `2`) sobre SFTP dedicado restrito ao Tailscale.

> Guia operacional completo: [docs/10-two-city-cross-backup.md](../../docs/10-two-city-cross-backup.md)

## Separação rigorosa

| Fluxo | Conta remota | Repositório criptografado | Tag |
|---|---|---|---|
| **Samsung → Surface Pro 4** | `restic-samsung` | `/srv/offsite/samsung/` (no Surface) | `samsung-essential` |
| **Surface Pro 4 → Samsung** | `restic-surface` | `/srv/dados/offsite/surface/` (no Samsung) | `surface-essential` |

- Senhas, chaves Ed25519, `authorized_keys` e `repository.id` são **distintos** para cada sentido.
- **Zero inflação 22× no pCloud:** os diretórios `/srv/dados/offsite`, `/srv/dados/two-city-work`, `/var/cache/two-city`, `/var/lib/two-city`, `/root/.cache/restic` e `/etc/two-city-backup` ficam completamente fora de `/srv/dados/backups/`. Veja `integration/pcloud-isolation.patch` e `systemd/samsung/samsung-backup.service.d/30-two-city-isolation.conf`.

## Estrutura

```text
stacks/two-city-backup/
├── .env.example
├── .gitignore
├── README.md
├── config/
│   ├── authorized_keys.example
│   ├── samsung-files.example
│   ├── samsung.exclude
│   ├── ssh_config.example
│   ├── sshd_config.example
│   ├── surface-files.example
│   ├── surface.exclude
│   └── tailscale-grants.hujson.example
├── integration/
│   └── pcloud-isolation.patch
├── scripts/
│   ├── install.sh
│   ├── stage-samsung.py
│   ├── stage-surface.py
│   ├── two-city
│   ├── two-city-preflight
│   ├── two-city-receive
│   └── verify-restore.py
├── systemd/
│   ├── two-city@.service
│   ├── two-city-sftp.socket.in
│   ├── two-city-sftp@.service.in
│   ├── samsung/
│   │   ├── samsung-backup.service.d/30-two-city-isolation.conf
│   │   ├── two-city-sftp.socket.d/20-dados.conf
│   │   ├── two-city-sftp@.service.d/20-dados.conf
│   │   ├── two-city@.service.d/20-dados.conf
│   │   ├── two-city-backup.timer
│   │   ├── two-city-retain.timer
│   │   └── two-city-verify.timer
│   └── surface/
│       ├── two-city-backup.timer
│       ├── two-city-retain.timer
│       └── two-city-verify.timer
└── tests/
    ├── test-engine.sh
    ├── test-pcloud-isolation.sh
    ├── test-restore.sh
    ├── test-schedule.py
    └── test-security.sh
```

## Agenda (`America/Sao_Paulo`)

Janela de blackout estrito ao redor de `04:35` (`brinabooks-backup.timer`) e `05:00` (`samsung-backup.timer`):

| Host | Backup diário | Verify domingo (`check` + restore amostra) | Forget/Prune domingo (exige verify OK) |
|---|---|---|---|
| **Samsung** | `08:00` | `12:00` | `16:00` |
| **Surface Pro 4** | `10:00` | `14:00` | `18:00` |

## Testes offline

```bash
cd stacks/two-city-backup
bash tests/test-engine.sh
bash tests/test-restore.sh
bash tests/test-pcloud-isolation.sh
bash tests/test-security.sh
python3 tests/test-schedule.py
```

Nenhum segredo real deve ser versionado neste diretório.
