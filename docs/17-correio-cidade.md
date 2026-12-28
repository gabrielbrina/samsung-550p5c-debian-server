# 17 — Correio de outra cidade

Deixe um texto ou áudio para o próximo login no **Surface** ou no **ThinkPad**. Cada cidade é um apelido do dispositivo. Ao iniciar a sessão, o notebook faz **um único SSH via Tailscale**. Só então o `samsung-server` entrega as mensagens daquele destino no seu chat privado do Telegram. **Zero GPS, zero rastreamento contínuo e zero containers extras.**

Em [`stacks/city-mail/`](../stacks/city-mail/), `city_mail.py` guarda a fila em SQLite, `deliver.py` faz a entrega e `client/brina-city-mail.service` chama `client/brina-city-mail-ping.sh` uma vez. Os testes ficam em `tests/test_city_mail.py`.

**Selada** significa pendente. O banco local mantém o texto, o `file_id` da voz, a origem opcional e os horários de criação e entrega, inclusive após o envio. Não há criptografia adicional. **A integração de `/correio` com o `brina-telegram-bot` fica para uma etapa separada.**

## 1. Preparar o Samsung

1. Use o **OpenSSH do Debian pela tailnet**. Restrinja o acesso à porta aos dois notebooks e use o IPv4 Tailscale de cada um no campo `from=` abaixo. Se o [Tailscale SSH](https://tailscale.com/docs/features/tailscale-ssh) estiver ativo, ele intercepta a porta 22. Nesse caso, use um endpoint OpenSSH em outra porta restrita à tailnet e configure `Port` para esse host em `~/.ssh/config` nos clientes. Exclua `brina-mail` das regras de login do Tailscale SSH para evitar acesso por fora do comando forçado.
2. Crie uma conta sem senha, com `/bin/sh` para o comando fixo do OpenSSH. Mantenha o código e as chaves autorizadas sob controle do root.

   ```bash
   sudo useradd --system --user-group --no-create-home --home-dir /etc/brina-city-mail --shell /bin/sh brina-mail
   sudo install -d -m 0755 /opt/brina-city-mail
   sudo install -m 0644 stacks/city-mail/city_mail.py /opt/brina-city-mail/
   sudo install -m 0755 stacks/city-mail/deliver.py /opt/brina-city-mail/
   sudo install -d -o brina-mail -g brina-mail -m 0700 /var/lib/brina-city-mail
   sudo install -d -o root -g brina-mail -m 0750 /etc/brina-city-mail /etc/brina-city-mail/.ssh
   sudo install -o root -g brina-mail -m 0640 /etc/brina-telegram-bot/telegram.token /etc/brina-city-mail/telegram_token
   ```

3. Reutilize o `ALLOWED_TELEGRAM_CHAT_ID` positivo de `/etc/default/brina-telegram-bot` e o token do [mesmo bot](09-telegram-bot-opencode.md). O SSH não herda as credenciais da unit do bot. O último comando copia o segredo para leitura pelo grupo dedicado. Repita-o ao trocar o token.

| Variável do servidor | Uso |
|---|---|
| `CITY_MAIL_DB_PATH` | Padrão `/var/lib/brina-city-mail/city_mail.db`, criado com modo `0600`. Também aceita `--db`. |
| `ALLOWED_TELEGRAM_CHAT_ID` | Um único chat privado. Obrigatório para enviar. |
| `TELEGRAM_TOKEN_FILE` | Tem prioridade sobre `$CREDENTIALS_DIRECTORY/telegram_token` e depois `TELEGRAM_BOT_TOKEN`. Nunca coloque o token na chave SSH. |
| `HTTP_TIMEOUT_SECONDS` | Padrão de 15 segundos por requisição. `--timeout` tem prioridade. |

## 2. Vincular uma chave a cada notebook

1. Em **cada notebook**, gere uma chave exclusiva com `ssh-keygen -t ed25519 -f ~/.ssh/brina-city-mail`. Disponibilize-a sem prompt no login. Copie apenas o conteúdo do arquivo `.pub` para o Samsung.
2. No Samsung, abra `sudoedit /etc/brina-city-mail/.ssh/authorized_keys`. Substitua os IPv4 de exemplo, o ID do chat e as chaves públicas. Mantenha uma linha por chave.

   ```text
   from="100.100.10.1",restrict,command="/usr/bin/env ALLOWED_TELEGRAM_CHAT_ID=123456 TELEGRAM_TOKEN_FILE=/etc/brina-city-mail/telegram_token /usr/bin/python3 -EsB /opt/brina-city-mail/deliver.py --target surface" ssh-ed25519 AAAA_CHAVE_SURFACE surface
   from="100.100.10.2",restrict,command="/usr/bin/env ALLOWED_TELEGRAM_CHAT_ID=123456 TELEGRAM_TOKEN_FILE=/etc/brina-city-mail/telegram_token /usr/bin/python3 -EsB /opt/brina-city-mail/deliver.py --target thinkpad" ssh-ed25519 AAAA_CHAVE_THINKPAD thinkpad
   ```

   ```bash
   sudo chown root:brina-mail /etc/brina-city-mail/.ssh/authorized_keys
   sudo chmod 0640 /etc/brina-city-mail/.ssh/authorized_keys
   ```

   [`restrict` do OpenSSH](https://man.openbsd.org/sshd.8#restrict) bloqueia PTY e encaminhamento de portas, agente e X11. O destino fixado na chave precisa coincidir com `SSH_ORIGINAL_COMMAND`. Só valem `surface`, `thinkpad`, `deliver surface` e `deliver thinkpad`. O Python nunca executa o texto recebido.

## 3. Ativar no Surface e no ThinkPad

Em cada notebook, ajuste o destino, o nome MagicDNS do Samsung e o caminho absoluto da chave.

```bash
install -Dm755 stacks/city-mail/client/brina-city-mail-ping.sh ~/.local/bin/brina-city-mail-ping.sh
install -Dm644 stacks/city-mail/client/brina-city-mail.service ~/.config/systemd/user/brina-city-mail.service
cat > ~/.config/brina-city-mail.env <<'ENV'
CITY_MAIL_TARGET=surface
CITY_MAIL_HOST=samsung-server.tailnet
CITY_MAIL_USER=brina-mail
CITY_MAIL_SSH_KEY=/home/seu-usuario/.ssh/brina-city-mail
CITY_MAIL_CONNECT_TIMEOUT=8
CITY_MAIL_STRICT=0
ENV
systemd-analyze --user verify ~/.config/systemd/user/brina-city-mail.service
systemctl --user daemon-reload
systemctl --user enable brina-city-mail.service
```

No ThinkPad use `CITY_MAIL_TARGET=thinkpad`. Só o destino é obrigatório. Sem `CITY_MAIL_SSH_KEY`, o cliente usa as identidades padrão do SSH. O primeiro acesso aceita uma chave de host nova. Confira a identidade do servidor antes de habilitar.

A unit roda quando o gerenciador do usuário inicia `default.target`. Deixe o *linger* desativado para evitar disparo no boot. Desbloquear a tela ou abrir outra sessão com o mesmo gerenciador ativo não dispara novo envio. Fora da tailnet, o script avisa uma vez e sai com sucesso. Com `CITY_MAIL_STRICT=1`, repassa o erro do SSH. Não há timer nem nova tentativa em segundo plano.

## 4. Selar e testar offline

Para deixar um texto de teste na fila real, execute no Samsung. A simulação mostra só contagens e dispensa credenciais.

```bash
cd /opt/brina-city-mail
sudo -u brina-mail python3 -B - <<'PY'
from city_mail import CityMailStore
with CityMailStore() as mail:
    mail.seal_text("surface", "Levar o adaptador na volta.", sender_host="casa")
    # Para voz, use mail.seal_voice("thinkpad", file_id, caption="Ouvir em casa")
PY
sudo -u brina-mail ./deliver.py --target surface --dry-run --json
```

No próximo login, o servidor envia em ordem de criação e marca cada confirmação separadamente. O bloqueio por destino evita duplicação entre logins simultâneos. Se o Telegram receber a mensagem e a confirmação se perder, o próximo login pode repeti-la. Para preservar uma [legenda de voz de até 1.024 caracteres](https://core.telegram.org/bots/api#sendvoice), o cabeçalho é omitido quando não cabe.

Na raiz do repositório, rode a suíte isolada, sem rede, chaves reais ou fila de produção.

```bash
python3 -B -m unittest discover -s stacks/city-mail/tests -v
bash -n stacks/city-mail/client/brina-city-mail-ping.sh
```
