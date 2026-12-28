# 16 — 🍳 Maestro (Tudo pronto ao mesmo tempo)

App web estático **zero-container**, **zero-CDN** e **100% client-side**, pensado para o **tablet na bancada da cozinha**. Escolha a hora de servir e o Maestro calcula quando começar cada preparo. No **Jantar de Domingo** das `20:15`, por exemplo, o forno começa a preaquecer às `18:45`, o frango entra às `19:00` e a salada fica para as `20:05`.

- **URL privada planejada** — `https://cook.home.gabrielbrina.com.br/`
- **Processamento e armazenamento** — 100% no navegador via **IndexedDB** (`maestro-db`), com fallback automático para `localStorage`. Nenhum plano sobe para o `samsung-server` e nenhum container adicional é criado.
- **Arquivos**
  - `stacks/maestro/index.html` — interface PT-BR, cronograma, checklist e ícones SVG inline
  - `stacks/maestro/styles.css` — tema AMOLED escuro, números tabulares, controles de pelo menos 48 px e `env(safe-area-inset-*)`
  - `stacks/maestro/app.js` — agendamento, contadores, alertas, armazenamento, backup JSON e service worker para cache local
  - `stacks/maestro/manifest.webmanifest` — metadados PWA e ícone SVG inline, sem assets externos

## Recursos

1. **Plano do jantar**
   - Toque no nome do plano para renomear, começar do zero ou carregar um modelo. A substituição pede confirmação.
   - Modelos disponíveis — **Jantar de Domingo**, **Noite da Massa**, **Bife à Parmegiana** e **Churrasco de Varanda**.
   - Em **Nova etapa**, informe nome, categoria e duração. A nota e as dependências são opcionais.
   - Toque em uma barra ou no nome da etapa para editar, duplicar, excluir ou mudar a posição no cronograma. A lista permanece em ordem de início.

2. **Cronograma de trás para frente**
   - Toque em **Servir às** para escolher o dia e a hora local. Confira o primeiro início e a duração total, incluindo os preparos em paralelo.
   - Em **Começar depois de**, marque o que precisa terminar antes. O editor bloqueia escolhas que criariam ciclos.
   - A ordenação topológica detecta ciclos. Na passagem inversa, cada etapa termina no primeiro início entre suas sucessoras ou na hora de servir se não houver sucessoras. Subtrair a duração fornece a hora de início.
   - Os losangos marcam o **caminho crítico**, inclusive em caso de empate. O Maestro avisa se o início previsto já passou.
   - **+5 min atraso** adia a hora de servir e desloca o cronograma inteiro, mantendo as marcações de conclusão.

3. **Sessão de cozinha**
   - **Iniciar** ativa a contagem até a próxima etapa e os contadores individuais em **Em andamento**. Marque cada preparo pronto para movê-lo para **Concluídos**.
   - **Pausar** congela os contadores. **Retomar** adia a hora de servir pelo tempo da pausa. **Reiniciar sessão** limpa as marcações e mantém o plano e o horário.
   - A **Web Audio API** gera os bipes de início, último minuto e fim. Use o alto-falante para silenciar e o menu **⋯ → Testar som** para conferir o volume.
   - O botão de sol solicita **Screen Wake Lock** nos navegadores compatíveis. Mantenha o app visível para receber alertas em tempo real. Após recarregar a página, toque na tela para liberar o áudio novamente.

4. **Backup JSON (celular ↔ tablet)**
   - Em **⋯ → Exportar plano**, salve `maestro-plano-YYYY-MM-DD.json`. O arquivo inclui nome, hora de servir (`HH:MM`), etapas, dependências e marcações. A data e a sessão ficam no dispositivo.
   - **Substituir** aplica a hora importada ao dia selecionado. **Mesclar como novas etapas** mantém o horário atual e recria os IDs e as referências entre as etapas importadas.
   - Validação de estrutura, IDs únicos, dependências existentes e sem ciclos, até 100 etapas de 1 a 1.440 minutos cada e arquivo de até 2 MB.

## Publicação no `samsung-server` (via Caddy existente)

1. Copie os quatro arquivos estáticos para o servidor.
   ```bash
   sudo install -d -m 0755 /srv/local/maestro
   sudo cp stacks/maestro/{index.html,styles.css,app.js,manifest.webmanifest} /srv/local/maestro/
   ```
2. Monte `/srv/local/maestro:/srv/maestro:ro` no `stacks/caddy-private/docker-compose.yml` (somente leitura) e adicione o matcher no `stacks/caddy-private/Caddyfile` dentro do bloco wildcard existente.
   ```caddyfile
   @cook host cook.home.gabrielbrina.com.br
   handle @cook {
     root * /srv/maestro
     file_server
   }
   ```
3. Valide a configuração e reinicie o `caddy-private` para aplicar a montagem.
   ```bash
   sudo systemctl restart caddy-private.service
   ```

> **PWA e tela acesa** — Acesse `https://cook.home.gabrielbrina.com.br/` na tailnet. Em HTTPS, o navegador pode registrar o service worker e guardar os arquivos para uso offline. Adicione o Maestro à tela inicial do tablet pelo menu do navegador.
