# 07 — Roadmap 2027 (`samsung-server`)

Plano prático e priorizado para evoluir o `samsung-server` ao longo de 2027, mantendo o servidor enxuto, previsível e seguro via Tailscale (zero portas expostas na internet pública e zero segredos neste repositório).

## Visão geral

| Etapa | Foco | Status |
|---|---|---|
| **Fase 0** | Gerenciador de senhas + folha de emergência offline | Começar aqui |
| **Fase 1** | BRINA Home (Glance) + Saúde & Watchdog | Planejado |
| **Fase 2** | Bot privado no Telegram (serviços + OpenCode Go) | Planejado |
| **Fase 3** | Backup cruzado entre cidades (Samsung ↔ Surface Pro 4) | Planejado |
| **Fase 4** | Utilidades pessoais (ChangeDetection.io, Homebox, BRINA Sunday Edition) | Planejado |
| **Estacionado** | Audiobookshelf (`BRINAAUDIO`) | Mais tarde na semana |

---

## Fase 0 — Gerenciador de senhas (começar aqui)

Fundação de segurança antes de adicionar novos serviços.

- **Cofre principal:** definir e padronizar **Bitwarden / Vaultwarden** no **ThinkPad**, **Android** e **Tablet** (sincronizado e com acesso offline de emergência).
- **Folha de emergência offline:** registrar em papel (guardado em local físico seguro) as chaves mestras essenciais:
  - Senha mestra do cofre (+ método/código de recuperação).
  - Acesso de recuperação do Tailscale e da conta de e-mail principal.
  - **Senha + salt do `pcloud-crypt`** (obrigatórios para restaurar qualquer backup criptografado do pCloud — sem eles, os arquivos em `pcloud-crypt` são irrecuperáveis).

**Critério de pronto:** cofre funcionando nos 3 dispositivos e folha de emergência conferida fisicamente.

---

## Fase 1 — BRINA Home (Glance) + Saúde & Watchdog

Visibilidade única do que está rodando e alerta antes de um disco ou backup falhar.

- **BRINA Home (`Glance`):** página inicial única servida via **Tailscale HTTPS** ("onde acessar o quê") reunindo links para os serviços do `samsung-server`, status básico e atalhos úteis.
- **Saúde do hardware:** monitoramento leve com **Beszel** + checagens de **SMART** (SSD 240 GB + HDD 1 TB) e **temperatura** (`lm-sensors`).
- **Watchdog de backup:** verificação automática da data/integridade do último backup em `/srv/dados/backups/` e do envio `rclone crypt` para o pCloud EU, sinalizando imediatamente quando atrasar ou falhar.

**Critério de pronto:** `BRINA Home` acessível por HTTPS apenas na tailnet, métricas de disco/temperatura visíveis e watchdog detectando falha simulada de backup.

---

## Fase 2 — Bot privado no Telegram (serviços + OpenCode Go)

Canal rápido no celular para alertas, consultas e assistência sem expor painéis web.

- **Restrição estrita:** bot travado exclusivamente no `chat_id` do usuário (qualquer outra origem é ignorada).
- **Alertas ativos:** notificações de saúde (temperatura, SMART, disco cheio) e de backup (sucesso/atraso/falha do watchdog).
- **Comandos de consulta:**
  - `/status` — resumo dos serviços essenciais (`jellyfin`, `qbittorrent-nox`, `tailscaled`, containers).
  - `/disco` — uso e saúde de SSD/HDD (`/srv/dados`).
  - `/backup` — data e resultado da última execução e verificação `cryptcheck`.
- **OpenCode Go:** integração no mesmo bot para conversar com o **OpenCode Go** diretamente pelo celular.

**Critério de pronto:** apenas o `chat_id` autorizado recebe resposta, os três comandos retornam dados reais e alertas da Fase 1 chegam no Telegram.

---

## Fase 3 — Backup cruzado entre cidades (Samsung ↔ Surface Pro 4)

Redundância geográfica entre dois hosts sob controle próprio.

- **Replicação criptografada via Tailscale:** cópia bidirecional/cruzada entre o `samsung-server` e o **Surface Pro 4** em outra cidade, usando apenas a rede Tailscale.
- **Regra do pCloud:** **não inflar o snapshot 22× do pCloud** — manter o escopo do `pcloud-crypt` enxuto e separar claramente o que é réplica local/cruzada entre os dois hosts daquilo que vai para o snapshot em nuvem.
- **Verificação:** agendamento incremental com checagem periódica de integridade e espaço livre nos dois lados.

**Critério de pronto:** replicação criptografada funcionando entre Samsung e Surface Pro 4 sem aumentar o tamanho do snapshot no pCloud.

---

## Fase 4 — Utilidades pessoais

Serviços leves que resolvem problemas concretos do dia a dia.

- **ChangeDetection.io (sem Chromium):** instalação enxuta baseada em requisições HTTP (baixo uso de RAM no i7/8 GB DDR3), vigiando:
  - Lançamento do **Omarchy 4.7**.
  - Atualizações/faixa segura do **`qbittorrent-nox`** (compatibilidade com MAM).
  - Monitoramento de **preços** selecionados.
- **Homebox:** inventário patrimonial das **duas cidades**, com registro de itens, números de série, **NF-e** e **garantias**.
- **BRINA Sunday Edition:** geração semanal automática de um **EPUB/PDF** para o **Kindle** consolidando destaques do **Readwise** + **BrinaBooks**.
- **BRINA Extras (`stacks/brina-extras/`):** 5 utilitários ultra-leves (teto total `800 MiB`), loopback-only via Caddy wildcard HTTPS na tailnet — detalhes em [`14-brina-extras.md`](14-brina-extras.md):
  - **Readeck** (`save.home.gabrielbrina.com.br`) — read-it-later leve.
  - **Copyparty (`min`)** (`files.home.gabrielbrina.com.br`) — navegador somente leitura de `/srv/dados` sem thumbnails nem indexação pesada.
  - **SilverBullet (`latest-slim`)** (`notes.home.gabrielbrina.com.br`) — base de notas Markdown sem Chromium.
  - **BentoPDF (`bentopdf-simple`)** (`pdf.home.gabrielbrina.com.br`) — utilitários de PDF client-side (`read_only: true`).
  - **ezBookkeeping** (`money.home.gabrielbrina.com.br`) — finanças pessoais em SQLite.

**Critério de pronto:** cada utilidade rodando de forma leve e independente, com links adicionados ao `BRINA Home`.

---

## Salvo para mais tarde na semana

- **Audiobookshelf (`BRINAAUDIO`):** servidor dedicado para audiolivros e podcasts com sincronização no **Android**.

---

## Invariantes de operação

- **Segurança:** zero portas expostas diretamente na internet; tudo acessível apenas via Tailscale.
- **Segredos:** nenhum token de bot, senha, salt do `rclone crypt` ou `chat_id` real deve ser versionado neste repositório.
- **Recursos:** priorizar stacks leves (8 GB DDR3, servidor headless).
- **Backup:** manter a disciplina de não duplicar arquivos grandes desnecessariamente no snapshot do pCloud.
