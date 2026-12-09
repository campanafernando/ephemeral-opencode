# Taxonomia de notificações — Assistant

Status: contrato de apresentação. Não altera o provider de envio; define como
mensagens automáticas são classificadas antes de ir para Telegram (ou canal
futuro).

## Princípio

Toda mensagem **automática** começa com uma tag entre colchetes e um emoji
curto. Mensagem escrita pelo operador ou resposta conversacional do Assistant
**não** usa tag. A tag é o marcador de “isto veio de worker/alerta”, não estilo
da persona.

```
[TAG] <emoji> <resumo curto>
<detalhe opcional, 1–3 linhas>
#provider
```

- No máximo **1 emoji de categoria + 1 de status**.
- Tag em maiúsculas, estável e pesquisável; emoji é só leitura humana.
- Sem PII, tokens, paths absolutos, nonce, prompt ou screenshot.
- Provider sempre no fim (`#linkedin`, `#gupy`, `#generic`), nunca hardcoded
  no texto.

## Tags

| Tag | Uso | Emojis de status |
|---|---|---|
| `[OBS]` | alerta operacional/infra: serviço, backup, Redis, browser, fila | 🚨 falha, ✅ recuperado, ⚠️ degradado, ℹ️ info |
| `[MON]` | ciclo do worker de monitoramento: started, scan, heartbeat, pausado, erro | 🛰️ started, 📡 scan, 📊 resumo, 😴 idle, ⏸️ pausado |
| `[JOB]` | vagas/oportunidades encontradas, shortlist, digest | 🆕 nova, 💼 digest, 🎯 match forte, ⭐ shortlist, 🗂️ expirada |
| `[FL]` | projetos e bids do Freelancer (monitor do bot) | 🔎 novos, 📌 status do bid, 💼 digest |
| `[APP]` | candidatura: draft, pronta, aguardando, submetida, falha, incerta | 📝 draft, ⏳ aguardando, ✅ submetida, ❌ falha, ❓ incerta |
| `[MSG]` | mensagem a recrutador: draft, aprovada, enviada, bloqueada | ✉️ draft, 💬 aprovada, 📤 enviada, 🚫 bloqueada |
| `[ACTION]` | precisa de você: CAPTCHA, login/2FA, confirmação, browser | 🙋 confirmar, 🔐 login, 📱 2FA, 🧩 CAPTCHA, 🖥️ browser |
| `[SYS]` | controle do próprio Assistant: kill switch, provider on/off, budget | ⚙️ config, 🛑 stop, ▶️ start |

`[OBS]` mantém compatibilidade com os alertas atuais do `backup-drive`.

## Envelope (metadados)

O renderer recebe um objeto, não texto pronto:

```json
{
  "kind": "job|monitor|obs|application|recruiter|action|sys",
  "event": "scan_finished|new_jobs|apply_submitted|captcha|...",
  "severity": "info|success|warn|error",
  "provider": "linkedin",
  "run_id": "run_...",
  "job_id": "job_...",
  "action_id": "act_...",
  "count": 12,
  "dedupe_key": "notify:...",
  "text": "resumo curto",
  "details": ["linha 1", "linha 2"]
}
```

`provider` vem do `ProviderDescriptor.notification_tag`/`display_name`; novos
providers ganham tag/emoji sem mudar o núcleo. Fallback: `#generic` e `🔔`.

## Exemplos

```
[OBS] 🚨 backup-drive timeout 3.0s
[OBS] ✅ backup-drive recuperado (1.8s)
[MON] 📡 scan linkedin ok · 42 vistas · 12 novas
[MON] 😴 monitor pausado por orçamento
[FL] 🔎 3 projetos novos no Freelancer
[FL] 📌 Atualização nos seus bids
[JOB] 💼 5 vagas remote LATAM · Python/backend
  1. 🎯 Backend Python — Acme — remote BR
  2. ⭐ Fullstack — Beta — remote LATAM
  #linkedin
[JOB] 🆕 1 vaga nova · score 0.87
  Backend Python — Acme — remote BR
  #linkedin
[APP] 📝 draft pronto · Backend Python — Acme
  aguardando sua confirmação
[APP] ✅ submetida · Backend Python — Acme
[APP] ❓ incerta · formulário mudou após o submit
[MSG] ✉️ draft para recrutador · Acme
[ACTION] 🧩 LinkedIn pediu CAPTCHA
  abra o browser, conclua e responda “feito”
[ACTION] 🙋 confirmar 3 candidaturas?
  IDs: A1, A3, A5 · CV EN · preview disponível
[SYS] 🛑 LinkedIn automation pausado pelo operador
```

## Regras de ruído

- Scan com **0 novas** → `[MON] 📊 0 novas` (no máximo 1 por janela).
- Scan com novas → `[JOB]` digest; não mandar `[MON]` separado no mesmo ciclo.
- Falha de provider → `[OBS] ⚠️` se recuperável; `[ACTION]` só se precisar de
  humano (login/CAPTCHA).
- Candidatura com sucesso → `[APP] ✅`; falha → `[APP] ❌`; estado ambíguo →
  `[APP] ❓` e nunca retry cego.
- Confirmação/ação → `[ACTION]`; o texto deve dizer o que fazer em uma linha.
- Dedupe por `dedupe_key`; cooldown por tag/provider; máximo de 1 digest por
  janela.

## Flags

| Flag | Default | Efeito |
|---|---|---|
| `BOT_NOTIFY_TAGS` | `1` | liga tags/emojis; OFF = texto puro legado |
| `PERSONAL_OPS_NOTIFY_MONITOR` | `1` | `[MON]` |
| `PERSONAL_OPS_NOTIFY_JOBS` | `1` | `[JOB]` |
| `PERSONAL_OPS_NOTIFY_APPLICATIONS` | `1` | `[APP]` |
| `PERSONAL_OPS_NOTIFY_MESSAGES` | `1` | `[MSG]` |
| `PERSONAL_OPS_NOTIFY_ACTIONS` | `1` | `[ACTION]` |
| `OBS_NOTIFY_TAGS` | `1` | `[OBS]` no provider de alertas |

Flags desligadas não mudam o worker; só o renderer. O envio continua no
provider existente (`notifications/`), com redaction e idempotência.

## Evolução

- Novo provider: registrar `notification_tag` e `icon` no descritor; o renderer
  usa `[JOB]`/`[MON]` conforme o `kind`, não conforme a rede.
- Novo canal (WhatsApp/e-mail): mesmo envelope; o adapter só formata/entrega.
- O LLM não inventa tags. Tags são geradas pelo renderer determinístico a
  partir de eventos; a persona só conversa.
