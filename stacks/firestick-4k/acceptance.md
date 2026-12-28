# Critério de Aceite — Fire TV Stick 4K (BRINAFLIX)

Marcar cada item na sala após provisionar o Fire Stick 4K:

## Infraestrutura e Rede
- [ ] Modelo validado via `./provision.sh <IP>` (`AFTKM` ou `AFTMA08C15`, Fire OS 8).
- [ ] Armazenamento livre em `/data` >= **1,5 GB** (`./doctor.sh <IP>`).
- [ ] Tailscale conectado, `Use Tailscale DNS` ativo, sem Exit Node, `Key Expiry` desabilitado.
- [ ] `flix.home.gabrielbrina.com.br` resolve para `100.90.66.39` com TLS válido (sem aviso de certificado).
- [ ] `tailscale ping firestick-sala` no Samsung mostra conexão **direct** (sem DERP persistente).
- [ ] Depuração ADB **desativada** após provisionamento.

## Reprodução (Direct Play — Zero Transcode de Vídeo)
Validar com `python3 check-playback.py` no `samsung-server` durante cada teste:
- [ ] **H.264 1080p + AAC + SRT** → `🟢 DIRECT PLAY`
- [ ] **HEVC 4K Main10 + EAC3/AAC + SRT** → `🟢 DIRECT PLAY`
- [ ] **AV1** (se disponível na biblioteca) → `🟢 DIRECT PLAY`
- [ ] **Legenda ASS** → renderização local (`Direct play ASS = ON`, zero burn-in transcode)
- [ ] **Legenda PGS** → renderização local (`Direct play PGS = ON`, zero burn-in transcode)
- [ ] **Seek (+5 min / -2 min)** sem travar nem acionar transcode de vídeo.
- [ ] **30 minutos contínuos** de reprodução estável sem queda de VPN nem pico térmico no Samsung.

## Uso Real na Sala
- [ ] Retomada após **standby** da TV mantém Tailscale conectado (ou reconecta em segundos).
- [ ] Retomada após **reboot completo** do Fire Stick testada e documentada.
- [ ] Perfis **Brina** e **Dudu** fáceis de usar (Quick Connect validado para `Dudu`).
- [ ] **HDMI-CEC** ligando a TV e selecionando a entrada HDMI pelo controle do Stick.
