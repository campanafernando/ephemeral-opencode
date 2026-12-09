# Custo

Meta ~US$ 20/mês. Cap no dashboard Railway. Sem GPU. Tudo
Railway + Google Drive (rclone). Serverless sleep onde possível. Nenhum custo extra
deste repo; não faz deploy. Números abaixo são a configuração sugerida, não medição.
O default é **6 serviços + 1 processo poller**; o legado fica fora desta conta.

## Serviços e recursos (default sugerido)

| Serviço | Memória | CPU | Sleep | Disco/volume | Notas |
|---|---|---|---|---|---|
| `opencode` | 1 GB | ~0.5 | não | `opencode-data` (ex.: 5 GB) | persistente; snapshots locais 3 |
| Postgres (gerenciado) | plano do provedor | — | não | incluído no plano | schema em `bridge/schema.sql`; acesso via `DATABASE_URL` |
| `bridge` | 256 MB | ~0.25 | não | — | API; pool PG 1–5 (`PG_POOL_MIN`/`PG_POOL_MAX`) |
| poller (processo `bridge`) | 128–256 MB | ~0.25 | não | — | 1 por bot/token; long-poll 25s; sem Celery/Redis |
| `opencode-backup` | 256 MB | ~0.25 | não | `opencode-backup-volume` 5 GB | retenção 100 + workspace 14; `*.db` |
| `opencode-panel` | 256 MB | ~0.25 | sim (serverless) | — | stateless |
| `browser` | 2 GB | ~0.5–1 | sim (serverless) | `browser-volume` | Chromium + Selkies pesado |

Sem Redis/Celery no default: o poller (`python -m app.poller`, processo separado;
a API nunca o inicia) faz long-polling direto na API do Telegram — timeout de 25s
(`TELEGRAM_POLL_TIMEOUT_S`), backoff de 10s em conflito 409, offset persistido no
Postgres. Custo dele é essencialmente o processo idle; não escalar 2 pollers para
o mesmo token (o segundo fica em backoff de 409).

P1: aplicar no dashboard — usage **soft 15 / hard 20**; `opencode` 1 GB; `browser` 2 GB;
`bridge`/`opencode-backup`/`opencode-panel` 256 MB; poller 128–256 MB; Postgres no
menor plano que caiba no cap. Limite total ~US$ 20/mês.

## Legado (fora do default)

Setup pessoal antigo; não entra nos ~US$ 20/mês acima. Só ligar se usar:

| Serviço | Memória | CPU | Sleep | Notas |
|---|---|---|---|---|
| `backup-drive` | 256 MB | ~0.25 | não | rclone; Celery 2; agendado |
| `backup-redis` | 128 MB | ~0.25 | não | broker do Celery do `backup-drive` |
| `telegram-bot` | — | — | — | bot anterior; no default, substituído por bridge + poller |

## O que reduz custo

- **Serverless sleep** em `browser` e `opencode-panel` (acorda por requisição); `opencode`
  persistente é necessário.
- **State-only backups**: workspace *manifest+diffs+untracked pequenos*, sem `.git`/binários;
  teto `WORKSPACE_MAX_BYTES` 100MB; `MAX_*`; não copiar mídia; `.gitignore` em repos.
  OpenCode snapshot `VACUUM INTO`, retenção 100 local+remoto; 3 locais.
- **Retenção**: `BACKUP_RETENTION=100`; `WORKSPACE_RETENTION=14` (source + matching no
  backup-drive); archive >7 dias no Drive (nunca `latest`); verificação antes de DELETE;
  não duplica por SHA-256 (idempotente). `RCLONE` sem egress extra interno Railway.
- **Cadência**: OpenCode backup ~3–5 min (link) + snapshot; workspace horário (producer);
  sync `15 3`, archive `45 3` (só no legado `backup-drive`, se ligado). Poller: long-poll
  contínuo, sem fila nem broker.
- **Imagens slim**: `node:22-slim`, `python:3.12-slim`, `no-cache`. `node_modules`/`.venv`
  não versionados.
- **Memória/volumes** como tabela; `browser` maior (Chromium); `opencode` DB pode crescer —
  monitorar volume; `VACUUM INTO`; limpar `shell`/`tool-output`.
- **MCPs duplicados** limpar (P1) reduz restarts; `railway` MCP local sem custo externo.
- **Custo Drive**: Google Drive storage; *state-only* pequeno; sem egress público.
  rclone remote privado. Sem object storage extra (P2 avaliar).

## O que cortar se estourar

- Reduzir memória `browser`→1 GB (com sleep), `opencode`→512MB se cabe.
- Reduzir frequência backup/sync/archive; `WORKSPACE_RETENTION`↓; `BACKUP_RETENTION`↓.
- Sleep `opencode-panel`; poller em escala 0 só se o bot não for usado; nunca 2 pollers
  para o mesmo token.
- `P2`: merge painel no `opencode`; object storage em vez de volume; sem `browser`
  quando não usado; Postgres gerenciado no menor plano.
- Legado (se ligado): `backup-drive` escala 0 quando idle; reduzir `CELERY_CONCURRENCY`;
  não rodar `backup-drive` + `backup-redis` se usar sync externo.

## Cap e observabilidade

Cap US$ 20; `railway logs`; `GET /health`; `GET /api/status`; snapshots counts; backup.log;
watchdog; `/health`/`/ready` do backup-drive (legado, se ligado). Sem segredos em logs.
Não iniciar produção em testes. Ver `docs/deploy.md`, `docs/security.md`.
P1 operacional não implementado aqui.
