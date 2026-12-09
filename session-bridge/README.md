# Session Bridge (P1b, read-only)

Sidecar Node ESM, sem dependências externas, que roda **dentro do container
`opencode`** e expõe uma allowlist estrita de leitura das sessões canônicas.
O OpenCode continua atendendo app/TUI/painel na instância existente; o sidecar
é apenas um processo adicional em `0.0.0.0:8788`.

Status: **P1b read-only**. Não cria sessão, não envia prompt, não interrompe,
não lê arquivos, shell, config ou credenciais. POST/PATCH/DELETE/PUT em
`/v1/*` retornam `403 {"error":"read_only"}`.

```
Gateway / bridges
     │  Bearer SESSION_BRIDGE_TOKEN (rede privada)
     ▼
session-bridge :8788
     │  Basic opencode:<senha de service.json> (loopback)
     ▼
opencode serve --service 127.0.0.1:49374
```

## Rotas

| Método | Rota | Auth | Upstream |
|---|---|---|---|
| `GET` | `/health` | pública | `GET /api/info` (com timeout curto) |
| `GET` | `/v1/sessions?project_id=&limit=&cursor=` | Bearer | `GET /api/session` |
| `GET` | `/v1/sessions/:id` | Bearer | `GET /api/session/{id}` |
| `GET` | `/v1/sessions/:id/messages?limit=&cursor=` | Bearer | `GET /api/session/{id}/message` |
| `GET` | `/v1/sessions/:id/handoff` | Bearer | metadata + amostra de até 10 mensagens |
| `POST/PATCH/DELETE/PUT` | `/v1/*` | Bearer | nenhum; `403 read_only` |

`limit` é 1–100 (default 50). `project_id` é repassado como o parâmetro
`project` do OpenCode; ele espera o **Project.ID do OpenCode**, não o
`personal/foo` do gateway. O mapeamento gateway → OpenCode ainda não existe
nesta fase. `cursor` é opaco e apenas repassado.

`GET /health` sempre responde `200` se o processo está vivo:

```json
{
  "ok": true,
  "service": "opencode-session-bridge",
  "version": "0.1.0",
  "read_only": true,
  "opencode_reachable": true,
  "opencode_version": "2.4.3"
}
```

Não há URL, senha, path absoluto ou erro cru nessa resposta. Se o upstream
estiver fora, `opencode_reachable` vira `false` e `opencode_version` vira
`null`, mas o health continua `200`; as rotas `/v1/*` respondem `503`.

Respostas de sessão (snake_case, compatíveis com `gateway/models.py`):

```json
{
  "id": "ses_...",
  "parent_id": null,
  "project_id": "...",
  "title": "texto redigido/truncado",
  "status": "idle | unknown",
  "outcome": "succeeded | failed | interrupted | null",
  "time": {"created": 1760000000000, "updated": 1760000100000},
  "created_at": "2026-12-03T...",
  "updated_at": "2026-12-03T...",
  "read_only": true,
  "source": "opencode"
}
```

O detalhe acrescenta `cost` e `tokens` numéricos. Lista e detalhe **não**
incluem `location.directory`, `metadata`, `agent`, `model` ou qualquer path
absoluto. `status` é inferido de `time.busy/time.idle`; como o P1b não consulta
`/api/session/active`, uma execução em andamento aparece como `unknown`.

Mensagens retornam somente papel, texto sanitizado/truncado e contagem de
tools:

```json
{
  "id": "msg_...",
  "role": "user | assistant | system | ...",
  "created_at": "...",
  "text": "texto redigido",
  "truncated": false,
  "tool_count": 2
}
```

Texto de `system`, `shell`, `compaction` e tipos desconhecidos não é exposto.
Argumentos, resultados e estado de tools são descartados. O texto de
user/assistant passa por redaction de PEM, Bearer/Basic, `password=...`,
tokens conhecidos (`sk-`, `ghp_`, `xox*`, `AKIA...`, etc.), e-mails e paths
absolutos `/root/...` ou `/home/...`, e é truncado em
`SESSION_BRIDGE_MESSAGE_MAX_CHARS` (default 2000).

Handoff não devolve transcript:

```json
{
  "session_id": "ses_...",
  "project_id": "...",
  "title": "...",
  "status": "idle",
  "summary": "título — trecho curto da última resposta",
  "deep_link": null,
  "created_at": "2026-12-03T...",
  "session_updated_at": "...",
  "messages_sampled": 10,
  "tool_count": 3,
  "read_only": true
}
```

`summary` é montado com a metadata da sessão + o primeiro texto de assistant
encontrado na amostra de até 10 mensagens (máx. 500 chars). `deep_link` fica
`null` até o formato de link ser confirmado.

## Segurança

- `SESSION_BRIDGE_TOKEN` é obrigatório. O processo não inicia sem ele. A
  comparação é feita com SHA-256 + `crypto.timingSafeEqual`; o token só é
  aceito no header `Authorization: Bearer ...`, nunca em query string.
- `GET /health` é a única rota pública. Todas as rotas `/v1/*`, inclusive as
  rejeitadas para escrita, exigem o Bearer. Erros de auth são genéricos
  (`401 {"error":"unauthorized"}`).
- O sidecar só conhece as rotas listadas acima. Não existe proxy genérico:
  `/v1/fs`, `/v1/shell`, `/v1/config`, `/v1/credentials` e caminhos com `..`
  retornam `404` antes de qualquer chamada upstream.
- `service.json` é lido de `OPENCODE_SERVICE_JSON`,
  `$XDG_STATE_HOME/opencode/service.json` ou
  `/root/.local/state/opencode/service.json`, nessa ordem. Só `{url,password}`
  são usados. O arquivo precisa apontar para loopback (`127.0.0.1`, `::1` ou
  `localhost`); URLs externas viram `503`.
- O cache é por `mtime + size`. Em `401` upstream, o arquivo é relido **uma
  vez** e a requisição é repetida; se continuar `401`, retorna
  `503 upstream_unavailable`. Conteúdo de `service.json`, `Authorization`,
  senha, body e prompt nunca são logados.
- Body de entrada limitado a 64 KB (acima disso, `413`). Resposta upstream
  limitada a 8 MB. Timeout de leitura default 10 s (1–30 s), health usa no
  máximo 2 s.
- Logs são JSON de uma linha com método, pathname, status e duração; sem query,
  headers, body, token, senha ou URL do upstream.

## Variáveis

| Variável | Default | Uso |
|---|---|---|
| `HOST` | `0.0.0.0` | bind; manter na rede privada |
| `PORT` | `8788` | porta do sidecar |
| `SESSION_BRIDGE_TOKEN` | — | **obrigatório**; Bearer de entrada |
| `OPENCODE_SERVICE_JSON` | ver acima | service registration do OpenCode |
| `SESSION_BRIDGE_TIMEOUT_SECONDS` | `10` | timeout upstream (1–30) |
| `SESSION_BRIDGE_TITLE_MAX_CHARS` | `120` | truncamento de título |
| `SESSION_BRIDGE_MESSAGE_MAX_CHARS` | `2000` | truncamento de mensagem |
| `SESSION_BRIDGE_LOG_LEVEL` | `info` | `debug`, `info`, `warn`, `error`, `silent` |

`SESSION_BRIDGE_READ_ONLY`, `SESSION_BRIDGE_ALLOW_PROMPT` e
`SESSION_BRIDGE_ALLOW_CREATE` ainda não são implementadas: esta versão é
sempre read-only. As flags de gateway permanecem responsáveis por decidir se
o sidecar é chamado.

## Rodar localmente

```bash
cd session-bridge
SESSION_BRIDGE_TOKEN="$(openssl rand -base64 48)" \
OPENCODE_SERVICE_JSON=/caminho/para/service.json \
HOST=127.0.0.1 PORT=8788 \
npm start
```

Em outro terminal:

```bash
curl -fsS http://127.0.0.1:8788/health

curl -fsS \
  -H "Authorization: Bearer $SESSION_BRIDGE_TOKEN" \
  "http://127.0.0.1:8788/v1/sessions?limit=10"

curl -fsS \
  -H "Authorization: Bearer $SESSION_BRIDGE_TOKEN" \
  "http://127.0.0.1:8788/v1/sessions/ses_.../messages?limit=20"
```

Testes (sem rede externa, sem `opencode serve`, sem segredos reais):

```bash
cd session-bridge
npm test          # node --test test/*.test.mjs
npm run check     # node --check session-bridge.mjs
```

Os testes sobem um fake OpenCode em `127.0.0.1:0`, gravam um `service.json`
temporário e cobrem health, auth, list/get/messages/handoff, redaction,
truncamento, 403, re-read em 401, upstream down e service.json ausente/fora do
loopback.

## Deploy P1b sem reiniciar o OpenCode

Pré-requisitos: acesso exec autorizado ao container `opencode`, token novo
(≥32 bytes) e o `service.json` existente em
`/root/.local/state/opencode/service.json`.

1. **Não** rode `opencode service set/restart/stop/start` e **não** faça
   redeploy do serviço `opencode` nesta fase. Qualquer um desses reinicia o
   servidor.
2. Entregue somente o diretório `session-bridge/` no container, por exec ou
   artifact autorizado, por exemplo em `/root/session-bridge/`. Não altere
   hostname, porta, senha ou `service.json`.
3. Gere o token sem imprimir em log/histórico e grave um env file 0600 no
   container. Evite adicionar `SESSION_BRIDGE_TOKEN` como variável do serviço
   Railway se isso disparar redeploy do `opencode`; passe o token apenas ao
   processo adicional:

   ```bash
   umask 077
   { printf 'SESSION_BRIDGE_TOKEN='; openssl rand -base64 48; } \
     > /root/.session-bridge.env
   chmod 600 /root/.session-bridge.env
   # registre o mesmo valor no secret manager do gateway, sem imprimir
   ```

4. Suba o processo adicional:

   ```bash
   set -a; . /root/.session-bridge.env; set +a
   export HOST=0.0.0.0 PORT=8788
   cd /root/session-bridge
   setsid nohup node session-bridge.mjs \
     >> /root/.local/share/opencode/log/session-bridge.log 2>&1 < /dev/null &
   echo $! > /root/.session-bridge.pid
   ```

5. Verifique localmente e pela rede privada:

   ```bash
   curl -fsS http://127.0.0.1:8788/health
   # de outro serviço Railway, na mesma rede privada:
   curl -fsS http://<opencode-service>.railway.internal:8788/health
   ```

   O resultado esperado tem `ok:true`, `read_only:true` e
   `opencode_reachable:true`. **Não** crie domínio público para 8788; a única
   barreira seria o Bearer.

6. Só depois ligue o gateway (`SESSION_BRIDGE_ENABLED=1`,
   `SESSION_BRIDGE_URL=http://<opencode-service>.railway.internal:8788`,
   `SESSION_BRIDGE_READ_ONLY=1`) em um projeto canário. O gateway continua com
   fallback read-only se o sidecar cair.

Supervisão: o P1b não altera `watchdog.sh`/`backup.mjs`. Se o processo morrer,
suba novamente com o mesmo comando; ele não sobrevive a restart/redeploy do
container (e o P1b justamente evita esses eventos). O log em
`/root/.local/share/opencode/log/session-bridge.log` não contém token, senha,
body ou prompt.

## Riscos conhecidos

- A senha do `service.json` é **admin-equivalente** no OpenCode. O sidecar
  limita as rotas, mas quem comprometer o processo ou o token pode tentar
  abusar do loopback; trate o container e o token como sensíveis.
- Redaction é melhor esforço. Títulos/mensagens podem conter PII ou segredos
  em formatos não previstos; não armazene transcripts e limite a retenção nos
  consumidores.
- A API v2 é experimental e o Dockerfile instala `@opencode/cli` sem pin.
  Confira `opencode_version` no health; se o major mudar, mantenha o gateway em
  fallback read-only até validar os shapes.
- O sidecar lê a página de mensagens inteira (até 8 MB) para depois redigir;
  tool args/output não são retornados, mas passam pela memória do processo.
- `status` não consulta `/api/session/active`; execuções em andamento aparecem
  como `unknown`.
- `project_id` usa o ID do OpenCode; o gateway ainda precisa mapear
  `personal/foo` → `Project.ID` via `location.directory`/`realpath`.
- 8788 sem domínio público. Se a rede privada for mal configurada, o Bearer é
  a última defesa.

## Rollback

1. Desligue o processo adicional (sem tocar no OpenCode):

   ```bash
   kill "$(cat /root/.session-bridge.pid)" 2>/dev/null || true
   ```

2. Remova `/root/session-bridge/`, `/root/.session-bridge.env` e
   `/root/.session-bridge.pid` se o sidecar não for mais usado.
3. No gateway, volte `SESSION_BRIDGE_ENABLED=0` e/ou use o fallback/cache
   read-only.
4. Não é necessário reiniciar o `opencode`; o rollback é só do processo
   adicional. O `service.json` e as sessões permanecem intactos.

## Incertezas desta fase

- Versão real em produção (o Dockerfile não pina): confirmar no health.
- `service.json` legível no container de produção: confirmar sem imprimir.
- Alcance de `<opencode-service>.railway.internal:8788` sem declarar porta no Railway.
- Formato de deep link de sessão: mantido `null`.
- Semântica exata de `cursor`/`order` e de `Project.ID` na v2.4.3.
- Comportamento de auth/erros em versões futuras da API experimental.
