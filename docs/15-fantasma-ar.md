# 15 — Fantasma (Memória visual das suas coisas)

App web estático **zero-container**, **zero-CDN** e **100% client-side**, pensado para o **S26 Ultra** e tablet Android. Fotografe a organização ideal de uma mochila, gaveta, cabeamento atrás da TV ou mala de viagem e, na próxima montagem, sobreponha a foto semitransparente à câmera ao vivo para notar imediatamente o que faltou.

- **URL privada planejada:** `https://ghost.home.gabrielbrina.com.br/`
- **Processamento e armazenamento:** 100% no navegador via **IndexedDB** (`fantasma-db`). Nenhuma foto sobe para o `samsung-server` e nenhum container adicional é criado.
- **Arquivos:**
  - `stacks/fantasma/index.html` — interface mobile-first escura + modo overlay fullscreen
  - `stacks/fantasma/styles.css` — tema AMOLED escuro com `env(safe-area-inset-*)` e controles touch-friendly
  - `stacks/fantasma/app.js` — IndexedDB, compressão de imagens em Canvas, câmera traseira (`getUserMedia`), comparação/piscar, filtros e backup JSON
  - `stacks/fantasma/manifest.webmanifest` — metadados PWA (ícone SVG inline, zero assets externos)

## Recursos

1. **Captura & Biblioteca local (IndexedDB):**
   - Tirar foto direto com a câmera traseira ou importar da galeria.
   - Redimensionamento automático no cliente (`1600 px` para sobreposição, `480 px` para miniatura JPEG) para manter o app rápido e o backup compacto.
   - Categorias: `Mochila`, `Gaveta`, `Cabos/TV`, `Viagem`, `Outro`.
   - Campo opcional de link do item no **Homebox** (aberto com validação `http://`/`https://`).
   - Busca instantânea e filtro por categoria.

2. **Modo Fantasma (Câmera traseira ao vivo):**
   - `navigator.mediaDevices.getUserMedia({ video: { facingMode: { ideal: "environment" } } })`.
   - Slider de opacidade suave (`0%–100%`, padrão `45%`).
   - **Piscar (`0% ↔ 65%`):** alterna automaticamente para destacar diferenças e itens ausentes.
   - **Comparar (segurar):** alterna enquanto o dedo está pressionado e volta à opacidade anterior ao soltar.
   - Filtros de contraste: `Normal`, `Fantasma` (tint ciano), `Inverter`.
   - Ajuste `cover` / `contain`, rotação em passos de `90°` e botão para ocultar o HUD inferior.
   - Fallback claro se a permissão da câmera for negada ou se a página estiver fora de HTTPS.
   - Encerramento automático dos tracks da câmera ao sair, trocar de aba ou fechar a página.

3. **Backup JSON (S26 Ultra ↔ Tablet Android):**
   - Exportação de todas as referências em `fantasma-backup-YYYY-MM-DD.json`.
   - Importação nos modos **Mesclar** ou **Substituir**, com validação de estrutura, URLs e `data:image/*`.

## Publicação no `samsung-server` (via Caddy existente)

1. Copie os arquivos estáticos para o servidor:
   ```bash
   sudo install -d -m 0755 /srv/local/fantasma
   sudo cp stacks/fantasma/{index.html,styles.css,app.js,manifest.webmanifest} /srv/local/fantasma/
   ```
2. Monte `/srv/local/fantasma:/srv/fantasma:ro` no `stacks/caddy-private/docker-compose.yml` (somente leitura) e adicione o matcher no `stacks/caddy-private/Caddyfile` dentro do bloco wildcard existente:
   ```caddyfile
   @ghost host ghost.home.gabrielbrina.com.br
   handle @ghost {
     root * /srv/fantasma
     file_server
   }
   ```
3. Valide e recarregue o `caddy-private`:
   ```bash
   sudo systemctl restart caddy-private.service
   ```

> **Requisito de câmera:** navegadores móveis exigem contexto seguro (`HTTPS`) para liberar `getUserMedia()`. Acesse sempre via `https://ghost.home.gabrielbrina.com.br/` na tailnet.
