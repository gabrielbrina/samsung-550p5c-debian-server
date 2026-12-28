# BRINAFLIX · Fire TV Stick 4K (8 GB)

Guia operacional e toolkit ADB/servidor para rodar **Tailscale + Jellyfin (BRINAFLIX)** em um **Amazon Fire TV Stick 4K (8 GB)** conectado ao `samsung-server` (`100.90.66.39` · `https://flix.home.gabrielbrina.com.br/`).

> **Princípio de ouro:** transformar o Fire Stick no decodificador e deixar o Samsung 550P5C (i7-3630QM, Intel HD 4000, sem HW encode/decode HEVC/AV1, ~79 °C em idle) **apenas servindo arquivos (Direct Play / Remux)** — **zero transcodificação de vídeo**.

## Arquivos desta pasta

| Arquivo | Função |
|---|---|
| `provision.sh` | Conecta via ADB, identifica modelo/SDK/ABI/armazenamento e instala o APK oficial do Tailscale |
| `doctor.sh` | Diagnóstico ADB: espaço livre em `/data`, pacotes instalados, interface VPN (`tun0`) e DNS |
| `launch.sh` | Atalhos ADB para abrir Tailscale/Jellyfin, digitar a URL do BRINAFLIX e confirmar diálogos (`keyevent 23`) |
| `audit-media.py` | Inventário `ffprobe` (somente leitura) classificando filmes/séries para Direct Play no `AFTKM` |
| `check-playback.py` | Consulta `/Sessions` no Jellyfin para confirmar `DirectPlay` vs `Transcode` em tempo real |
| `tailscale-grants.hujson` | Snippet Tailscale ACL/Grants de privilégio mínimo (`tag:tv` → `100.90.66.39:443`) |
| `acceptance.md` | Checklist de aceite na sala (30 min estáveis, zero transcode, standby/reboot) |

---

## 1. Conferir a geração do Fire Stick 4K (8 GB)

Os 8 GB sozinhos não identificam a geração. Rode `./provision.sh <IP>` para conferir `ro.product.model`:

| Modelo | Código | Sistema | Tailscale atual |
|---|---|---|---|
| Fire TV Stick 4K (2018) | `AFTMM` | Fire OS 6 | ❌ Incompatível |
| Fire TV Stick 4K 2ª gen (2023) | `AFTKM` | Fire OS 8 | ✅ Ideal (2 GB RAM, Wi-Fi 6, HW HEVC Main10/AV1/VP9) |
| Fire TV Stick 4K Plus (2025) | `AFTMA08C15` | Fire OS 8 | ✅ Compatível |
| Fire TV Stick 4K Select / 2026 | Vega OS | Vega OS | ❌ Incompatível |

---

## 2. Tailscale no Fire OS

- **Instalação:** o Tailscale saiu da Amazon Appstore; baixe o **APK Universal oficial** em `https://pkgs.tailscale.com/stable/#android` e instale via `./provision.sh <IP> <caminho-do-apk>`.
- **Autenticação:** autorize a permissão de VPN no Fire OS e autentique via QR Code no celular.
- **DNS:** ative **Use Tailscale DNS**, **sem Exit Node** (o Split DNS `home.gabrielbrina.com.br → 1.1.1.1` já está configurado no Tailscale Admin). Não use outras VPNs ou ad-blockers baseados em VPN.
- **Boot / Standby:** habilite *Always-on VPN* se o Fire OS exibir a opção. Teste reinicialização completa e retorno do standby — não presuma reconexão automática sem validar.
- **Fonte de energia:** use a **fonte na tomada** (não a USB da TV) para manter standby e VPN estáveis quando a TV desligar.
- **Foco do controle remoto:** se o D-pad perder foco em algum diálogo de permissão, use `./launch.sh <IP> ok` (`input keyevent 23`) ou um mouse Bluetooth.

### Rede e DERP

- Preferir **Wi-Fi 5 GHz** (ou Wi-Fi 6 no `AFTKM`), mantendo MTU padrão do Tailscale (`1280`) e IPv6 funcional para facilitar conexão **direct** (sem DERP).
- Validar no `samsung-server` durante o streaming:
  ```bash
  tailscale ping firestick-sala
  tailscale status
  tailscale netcheck
  ```

---

## 3. Jellyfin for Android TV — configuração exata (Direct Play)

Instale **Jellyfin for Android TV** pela Amazon Appstore (versão `0.20.x`).
URL manual do servidor: `https://flix.home.gabrielbrina.com.br/` (ou use `./launch.sh <IP> type-url` com o campo de texto focado!).

### Settings → Playback (no app da TV)

| Opção | Valor recomendado |
|---|---|
| Video player | **Built-in video player (ExoPlayer/Media3)** |
| Max streaming bitrate | **100 Mbps** (evita cap artificial; limite prático HEVC do `AFTKM` ~35 Mbps) |
| H.264 / HEVC levels | **Auto** |
| HDR formats | **Auto** |
| Audio output | **Direct** |
| AC3 / EAC3 bitstream | **Auto** |
| DTS / TrueHD bitstream | **Auto** (validar na TV/soundbar) |
| Downmix to stereo | **OFF** inicialmente (forçar downmix no app pode pedir conversão no servidor) |
| Direct play PGS subtitles | **ON** |
| Direct play ASS subtitles | **ON** (experimental — usa `libass` local no v0.20) |
| Burn in subtitles when transcoding | **OFF** |

> *Nota:* o `libVLC` integrado foi removido no v0.17. Para arquivos problemáticos isolados, o VLC externo fica como contingência.

### Blindagem recomendada no servidor (quando for ativar)

Em `Painel → Usuários → Brina / Dudu → Reprodução de mídia`:
- ✅ Permitir reprodução de mídia
- ❌ Permitir transcodificação de vídeo (evita fritar o i7-3630QM)
- ❌ Permitir transcodificação de áudio (liberar só se algum filme antigo precisar)
- ✅ Permitir conversão sem recodificação (Remux)
- **Quick Connect:** ideal para autenticar o usuário **`Dudu`** pelo celular sem deixar a conta admin **`Brina`** logada permanentemente na TV.

---

## 4. Higiene de armazenamento (8 GB)

- Meta operacional: manter **1,5–2,0 GB livres** em `/data` (`./doctor.sh <IP>`).
- Instalar apenas **Jellyfin**, **Tailscale** e os apps essenciais de streaming.
- Desativar autoplay de vídeos/áudio promocionais nas configurações do Fire TV.
- Usar **Clear Cache** periodicamente nos apps (nunca *Clear Data* no Tailscale/Jellyfin para não perder login).
- Evitar launchers alternativos, "cleaners" e scripts agressivos de debloat.

---

## 5. Provisionamento rápido via ADB (no Linux/Omarchy)

1. No Fire Stick: **Configurações → Meu Fire TV → Sobre** → pressione **Selecionar 7 vezes** no nome do dispositivo → volte em **Opções para desenvolvedores** → ative **Depuração ADB** (e *Apps de fontes desconhecidas* para o Tailscale).
2. Anote o IP do Fire Stick em **Sobre → Rede** (ex.: `192.168.1.50`).
3. No computador (`adb` já está instalado em `/usr/bin/adb`):
   ```bash
   cd ~/Code/samsung-550p5c-debian-server/stacks/firestick-4k
   ./provision.sh 192.168.1.50 ~/Downloads/tailscale-android-universal-*.apk
   ./doctor.sh 192.168.1.50
   ```
4. **Ao terminar:** desative **Depuração ADB** no Fire Stick. Nunca exponha a porta TCP `5555` à internet.

---

## 6. Isolamento de privilégio mínimo (opcional recomendado)

Veja `tailscale-grants.hujson`: dê ao Fire Stick o nome `firestick-sala`, tag `tag:tv`, **Disable Key Expiry** e acesso somente a `100.90.66.39:443`.
Como a porta `443` do Caddy serve outros serviços privados (`torrents.`, `health.`, etc.), quando o Fire Stick entrar na tailnet vale adicionar uma regra no `Caddyfile` restringindo o IP Tailscale da TV exclusivamente ao host `flix.home.gabrielbrina.com.br`.
