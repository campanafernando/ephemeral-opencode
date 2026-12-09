# gateway — Workspace Gateway (P0)

Biblioteca Python **read-only por padrão** do control plane. O Telegram é uma
bridge opcional; o gateway não depende dele e não cria um serviço/broker novo.
A malha de jobs/eventos é a existente (`backup-drive` FastAPI/Celery +
`backup-redis`).

## P0

- `ProjectRegistry`: lê `PROJECTS.md` + descobre repos em `personal/`, `z2/`,
  `infra/`, com allowlist de workspace e exclusão de `z2/distributed-config`.
- `RepoAdapter`: status/branch/último commit/diff resumido, leitura de arquivos
  permitidos com redaction; comandos git fixos, sem shell, com timeout.
- `SessionAdapter` **stub** read-only: lista/resume metadados; não cria sessão
  nem envia prompt.
- `Bridge` protocol + `TelegramBridge` fino (sem rede no adaptador).
- `Policy` + `Approval`: nonce único, escopo, TTL, single-use e auditoria.
- `Gateway` facade read-only + event bus in-memory + serialização pública sem
  path absoluto/nonce/PII.
- Feature flag `GATEWAY_ENABLED=0` (default). Com OFF, o bot atual não muda.

O contrato HTTP `/api/gateway/*`, a fila Celery `gateway` e o sidecar de sessões
são P1; ver `docs/gateway.md` e `docs/session-bridge.md`. A integração real do
long polling do Telegram ao gateway também é P1, atrás de flag; o adaptador P0
já está pronto e o bot atual permanece intocado.

## Estrutura

```
gateway/
  config.py, errors.py, models.py, redact.py, sessions.py, timeutil.py
  registry.py, adapters/repo.py
  bridges/base.py, bridges/telegram.py
  policy.py, approvals.py
  facade.py, events.py, ids.py, serialization.py
```

Os contratos compartilhados foram congelados durante o P0 para permitir os
worktrees `gateway-core` e `gateway-policy` sem edição concorrente; ambos já
foram mergeados no `main`.

## Testes

Do repo raiz:

```bash
python3 -m pytest gateway/tests -q
# ou
cd gateway && python3 -m pytest -q
```

Os testes usam um workspace fake com repos git sintéticos; sem rede, sem shell
arbitrário e sem segredos reais. O adapter de produção usa apenas argv fixo de
git (`git -C <path> status`, `log`, `diff`) com `shell=False`.
