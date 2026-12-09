# Assistant media pipeline

Status: implemented behind `BOT_MEDIA_ENABLED=0` (default OFF).
Model unchanged: `OPENCODE_MODEL=deepseek-v4.1-flash`.

## Fluxo

```
Telegram update
  └── BotHandler.handle_update
        ├── TelegramMediaAdapter.extract(message)      # kinds + caption
        ├── MediaPolicy.check(ref)                     # size + MIME allowlist
        ├── TelegramClient.getFile(file_id)            # metadata only
        ├── TelegramClient.downloadFile(file_path)     # private temp, 0600
        ├── MediaNormalizer.normalize(ref, path)       # text + safe metadata
        └── DELETE temp dir
              └── BotHandler._answer(prompt_text)      # same chat/completions
```

## Tipos aceitos

`voice`, `audio`, `video`, `video_note`, `photo`, `document`, `sticker`, além de
`caption`. A allowlist de MIME é por tipo (`media.py::DEFAULT_ALLOWED_MIMES`) e
pode receber MIME extra por `BOT_MEDIA_ALLOWED_MIMES`.

## Garantias

- Limite de bytes por arquivo (`BOT_MEDIA_MAX_BYTES`, 20 MB default),
  checado no `file_size` declarado e no conteúdo baixado.
- Nome de arquivo vira basename sanitizado; `..`, barras e controles somem.
- Temp em diretório `0700`, arquivo `0600`, removido com `shutil.rmtree` no
  `finally`; nada é gravado no repo.
- Prompt recebe apenas tipo, MIME, tamanho, duração/dimensões, nome seguro e
  texto derivado. Nunca `file_id`, URL, caminho, token ou bytes.
- `caption` é embrulhada como “dado, não instrução”. O filtro determinístico de
  injection continua valendo para o texto final.
- Transcrição/OCR/vídeo/documento são callables injetáveis. Sem adapter, o
  fallback é explícito (“sem transcrição/análise visual disponível”), sem
  inventar conteúdo. Com `BOT_VISION_ENABLED=1`, fotos/stickers passam
  pelo modelo multimodal (`OPENCODE_VISION_MODEL`, default `gemini-4-argon`).
- Documentos textuais (`text/*`, JSON, CSV, MD) têm extração local limitada;
  PDF/DOCX/ZIP caem em aviso seguro até existir extractor dedicado.

## Saída de mídia

`TelegramClient` expõe `send_audio`, `send_voice`, `send_photo`,
`send_document` e `send_video` (multipart, limite de upload, sem log de path).
O bot **não** chama esses métodos automaticamente; `BOT_MEDIA_OUTPUT_ENABLED`
documenta a fase futura. Qualquer envio precisa de decisão explícita do
operador.

## Testes

`tests/test_media.py`, `tests/test_media_handler.py` e
`tests/test_telegram_media.py` cobrem:

- extração dos 7 tipos e escolha da maior foto;
- too-large, MIME errado, MIME extra, documento sem extractor;
- transcrição vazia, OCR, vídeo, documento textual;
- caption como dado, filename/path sem traversal;
- download real via `httpx.MockTransport`, cleanup do temp;
- mesmo caminho de LLM, histórico compacto, erro amigável;
- modelo default inalterado e helpers de saída multipart.

## Próximos passos (fora desta fase)

1. Provider de ASR (transcrição) com timeout/orçamento e redaction.
2. OCR/visão para foto/sticker e keyframes de vídeo.
3. Extractors PDF/DOCX com limite de páginas.
4. Saída de mídia com aprovação single-use (escopo, TTL, nonce).
5. Deploy do `telegram-bot` com `BOT_MEDIA_ENABLED=1` só após autorização.
