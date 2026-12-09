# Custo

Meta ~US$ 20/mês. Cap no dashboard Railway. Sem GPU. Tudo
Railway + Google Drive (rclone). Serverless sleep onde possível. Nenhum custo extra
deste repo; não faz deploy. Números abaixo são a configuração sugerida, não medição.

## Serviços e recursos (P1 sugerido)

| Serviço | Memória | CPU | Sleep | Disco/volume | Notas |
|---|---|---|---|---|---|
| `opencode` | 1 GB | ~0.5 | não | `opencode-data` (ex.: 5 GB) | persistente; snapshots locais 3 |
| `opencode-backup` | 256 MB | ~0.25 | não | `opencode-backup-volume` 5 GB | retenção 100 + workspace 14; `*.db` |
| `opencode-panel` | 256 MB | ~0.25 | sim (serverless) | — | stateless |
| `browser` | 2 GB | ~0.5–1 | sim (serverless) | `browser-volume` | Chromium + Selkies pesado |
| `backup-drive` | 256 MB | ~0.25 | não | — | rclone; Celery 2; agendado |
| `backup-redis` | 128 MB | ~0.25 | não | pequeno | broker `backup` |

P1: aplicar no dashboard — usage **soft 15 / hard 20**; `opencode` 1 GB; `browser` 2 GB;
`backup`/`opencode-panel`/`backup-drive` 256 MB; Redis 128 MB. Limite total ~US$ 20/mês.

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
  sync `15 3`, archive `45 3`. `backup-drive` leve. `Celery 2`.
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
- Sleep `opencode-panel`; `backup-drive` escala 0 quando idle; reduzir `CELERY_CONCURRENCY`.
- `P2`: merge painel no `opencode`; object storage em vez de volume; sem `backup-redis`
  (in-memory?) — não recomendado para Celery; sem `browser` quando não usado.
- Não rodar `backup-drive` + `backup-redis` se usar sync externo; cortar `P1` extras.

## Cap e observabilidade

Cap US$ 20; `railway logs`; `GET /health`; `GET /api/status`; snapshots counts; backup.log;
watchdog; `/health`/`/ready` backup-drive. Sem segredos em logs. Não iniciar produção em
testes. Ver `docs/deploy.md`, `docs/security.md`. P1 operacional não implementado aqui.
