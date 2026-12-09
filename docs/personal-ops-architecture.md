# Personal Ops — arquitetura hexagonal + event-driven

> **Exemplo do operador / legado:** arquitetura do módulo pessoal de jobs
> (LinkedIn/personal-ops), não parte do default whitelabel de 6 serviços.
> Remova este doc e os módulos listados em
> [personal-modules.md](personal-modules.md) para um fork público limpo.

Status: contrato de arquitetura. Implementação incremental; flags OFF.

## Princípio

O Gateway/API é **adaptador de entrada**. O núcleo de personal-ops não importa
FastAPI, Celery, Playwright, Redis, Telegram ou SDK de LLM. Celery é malha de
**eventos idempotentes**, não cadeia de chamadas diretas.

```
Telegram / HTTP / CLI          (adapters de entrada)
        │
        ▼
personal_ops/application       (casos de uso)
        │  ports
        ▼
personal_ops/domain            (regras puras)
        ▲
        │  adapters de saída
Browser/CDP · Drive/rclone · Telegram notifier · Redis/outbox · LLM
```

## Estrutura alvo

```
backup-drive/personal_ops/
  domain/        models.py events.py criteria.py errors.py
  ports/         job_source.py browser.py cv_store.py notifier.py
                 event_publisher.py job_queue.py clock.py
  application/   search_jobs.py prepare_application.py
                 submit_application.py monitor.py quick_check.py
  adapters/
    inbound/     http.py celery.py
    outbound/    linkedin_browser.py rclone_cv.py telegram_notify.py
                 redis_outbox.py
  composition.py
```

- `domain/` não importa framework nem I/O.
- `application/` orquestra portas; nenhum `httpx`/`subprocess`/`playwright`.
- `adapters/inbound` traduz HTTP/evento → caso de uso e erros → status.
- `adapters/outbound` implementa portas; segredos só aqui.
- `composition.py` é o único lugar que lê env e monta implementações.

## Eventos

Envelope versionado:

```json
{
  "event_id": "evt_...",
  "type": "opportunity.found",
  "version": 1,
  "occurred_at": "2026-...Z",
  "aggregate_id": "job_...",
  "correlation_id": "run_...",
  "causation_id": "evt_...",
  "idempotency_key": "monitor:...",
  "payload": {}
}
```

Eventos iniciais:

| Evento | Produtor | Consumidor |
|---|---|---|
| `monitor.completed` | scan Celery | quick-check |
| `opportunity.found` | scan/provider | alerta persona |
| `opportunity.alert` | quick-check | notifier Telegram |
| `application.prepared` | apply use case | chat/bridge |
| `application.submitted` | apply use case | audit/notifier |
| `needs_human` | apply/browser | chat do operador |
| `quickcheck.requested` | API/chat | quick-check |

## Outbox e idempotência

- Caso de uso grava estado + evento em outbox na mesma transação lógica.
- Dispatcher publica no Celery com `task_id=event_id`.
- Consumidor faz `SET NX personal:event:<id>` antes do efeito; replay é no-op.
- `acks_late`, retries limitados, dead-letter; timeout → `uncertain`, sem retry
  cego de efeito externo.
- Filas existentes: `personal_monitor`, `personal_apply`, `observability`.
  Nenhum broker/fila/serviço novo.

## Acoplamentos proibidos

- Router FastAPI chamando Playwright/LLM/rclone diretamente.
- Task Celery chamando outra task em cadeia síncrona.
- LLM decidindo shell, URL arbitrária ou credencial.
- `opencode`/`browser` reiniciados para aplicar mudança de API.
- Evento com PII/segredo no payload; usar refs/hashes e TTL curto.

## Migração

1. Manter módulos atuais (`linkedin_provider`, `linkedin_apply`,
   `personal_linkedin`, `personal_alert`) como adapters/shim.
2. Introduzir `personal_ops/domain` + `ports` sem mover arquivos de uma vez.
3. Fazer `personal_api.py`/tasks chamarem casos de uso.
4. Testes puros do domínio + contrato dos adapters.
5. Só então habilitar flags e runner real.

## Aceite

- Nenhum import de framework em `personal_ops/domain` ou `application`.
- Teste de arquitetura (AST/import scan) falha se `domain` importar FastAPI,
  Celery, Playwright, httpx, redis ou subprocess.
- Replay de evento não duplica candidatura/mensagem.
- `/health`, `/ready`, `/api/tasks` e `tasks.py` inalterados.

## Canais de candidatura (não só Easy Apply)

O domínio não assume LinkedIn Easy Apply. Cada `JobPosting` carrega
`apply_channel` e `external_url`:

| Canal | Adapter | Comportamento |
|---|---|---|
| `linkedin_easy_apply` | `LinkedInEasyApplyAdapter` | modal nativo, CV do Drive, preview/confirm |
| `external_ats` | `GenericFormAdapter` | abre ATS (Gupy, Greenhouse, Lever, Workday), mapeia campos, pausa no submit |
| `gupy` | `GupyAdapter` (especialização) | seletores/convenções Gupy; login humano se necessário |
| `email` | `EmailDraftAdapter` | rascunho + confirmação; sem envio automático |

Contrato:

```text
ApplicationChannel.prepare(job, profile, cv_ref) -> Preview | NeedsHuman
ApplicationChannel.submit(confirmation_token) -> Submitted | NeedsHuman | Uncertain
```

- `BrowserAutomation` é genérico (`goto`, `fill`, `upload`, `click`,
  `screenshot`, `detect_challenge`), não específico de LinkedIn.
- `FormFieldMapper` só preenche campos conhecidos; campo obrigatório
  desconhecido → `needs_human` com label, nunca chute.
- CAPTCHA/login/2FA/consentimento → `needs_human`; operador atua no browser.
- Busca não filtra Easy Apply por default; o card mostra o canal.
- Um adapter novo não muda o fluxo do chat: `ApplicationOrchestrator` escolhe
  pelo `apply_channel`.
