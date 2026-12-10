# Custo

Meta ~US$ 20/mês. Cap no dashboard Railway. Sem GPU. Tudo
no provedor do perfil (referência: Railway), arquivamento off-host pelo
operador fora deste repo. On-demand (stop/start) no browser; sleep no painel
opcional. Nenhum custo extra
deste repo; não faz deploy. Números abaixo são a configuração sugerida, não medição.
O perfil é **6 serviços (painel opcional) + 1 processo poller por token**.

## Serviços e recursos (default sugerido)

| Serviço | Memória | CPU | Sleep | Disco/volume | Notas |
|---|---|---|---|---|---|
| `opencode` | 1 GB | ~0.5 | não | `opencode-data` (ex.: 5 GB) | persistente; snapshots locais 3 |
| Postgres (gerenciado) | plano do provedor | — | não | incluído no plano | schema em `bridge/schema.sql`; acesso via `DATABASE_URL` |
| `bridge` | 256 MB | ~0.25 | não | — | API; pool PG 1–5 (`PG_POOL_MIN`/`PG_POOL_MAX`) |
| poller (processo `bridge`) | 128–256 MB | ~0.25 | não | — | 1 por bot/token; long-poll 25s; sem Celery/Redis |
| `opencode-backup` | 256 MB | ~0.25 | não | `opencode-backup-volume` 5 GB | retenção 100 + workspace 14; `*.db` |
| `opencode-panel` (opcional) | 256 MB | ~0.25 | sim (serverless) | — | login/link/QR/status; removível após paridade do mobile bridge (o perfil de referência removeu) |
| `browser` | 2 GB | ~0.5–1 | on-demand (stop/start) | `browser-volume` | Chromium + Selkies; manter só enquanto em uso |

Sem Redis/Celery no default: o poller (`python -m app.poller`, processo separado;
a API nunca o inicia) faz long-polling direto na API do Telegram — timeout de 25s
(`TELEGRAM_POLL_TIMEOUT_S`), backoff de 10s em conflito 409, offset persistido no
Postgres. Custo dele é essencialmente o processo idle; não escalar 2 pollers para
o mesmo token (o segundo fica em backoff de 409).

P1: aplicar no dashboard — usage **soft 15 / hard 20**; `opencode` 1 GB; `browser` 2 GB;
`bridge`/`opencode-backup` 256 MB (painel opcional, 256 MB); poller 128–256 MB; Postgres no
menor plano que caiba no cap. Limite total ~US$ 20/mês.

**Browser on-demand:** o `browser` é o item mais caro por hora acordado. Em vez de 24/7,
`scripts/browser-on-demand.sh stop` remove só o deployment ativo (serviço, volume `/config` e
domínio Selkies ficam) e `start` sobe o mesmo stage quando alguém vai usar. A automação
`browser-idle-stop` (15 min) só para quando não há aba busy/lent/handoff e nada foi usado por
~30 min. Duty de 2–4 h/dia (~8–17%) fica em ~US$ 5–10/mês nas tarifas de referência; 24/7
custa várias vezes isso. O Selkies (L0) é mantido — noVNC/VNC foi rejeitado.

## Perfil leve (P1) — faixas por uso, não fatura

Faixas genéricas estimadas com os preços unitários do perfil de referência
(RAM ~US$ 10/GB-mês · CPU ~US$ 20/vCPU-mês · egress ~US$ 0,05/GB · volume
~US$ 0,15/GB-mês). Em hosts com outra tabela, vale a fórmula: some
`RAM média (GB) × 10 + CPU média (vCPU) × 20 + egress público × 0,05`.
Números abaixo são estimativas de dimensionamento, não medição de nenhuma
instância.

Onde o custo mora no serviço `opencode` sempre ligado (≈2/3 a 3/4 é RAM):

- Servidor ocioso ~0,9–1,2 GB (piso ~US$ 11–12/mês só do serviço, com CPU
  baixa, egress pequeno e volume de poucos GB);
- cada MCP por sessão soma dezenas de MB permanentes — com várias sessões
  concorrentes são centenas de MB sem ninguém usando. Desligar o MCP da
  plataforma no perfil leve é o maior corte único;
- browse MCP + relay residentes custam pouco (dezenas de MB): manter, o
  browser é a frente principal;
- watchdog que dispara um processo CLI completo a cada 20 s custa CPU
  contínua; probe via `curl` a cada 60 s elimina isso;
- snapshot de DB a cada 15 min gera dezenas de GB/mês de tráfego (em rede
  privada, em geral não cobrado); a cada 1 h reduz CPU e churn, à custa
  de RPO pior;
- sessões pesadas disparam a memória bem acima do ocioso: o cap de ~3 GB
  do perfil leve é guarda-corpo contra crescimento sem limite, não
  alocação — sessão que passa do cap morre por OOM.

Só o serviço `opencode`, nas faixas de referência: **P1 leve sempre ligado
~US$ 12–19/mês**; P2 dormível atrás de gateway fino ~US$ 5,5–9/mês (cold
start e perda de cron em-processo — projeto futuro, ver
[opencode/README.md](../opencode/README.md)); P3 sob demanda
~US$ 3,5–5/mês. O total do projeto depende também do duty do `browser`
(serviço separado, dormível) e dos demais serviços — some as faixas, não
copie um total único. Detalhes do perfil e envs:
[opencode/README.md](../opencode/README.md) e
[docs/deploy.md](deploy.md) (seção do perfil leve).

## O que reduz custo

- **On-demand/sleep** no `browser` (stop/start; serviço/volume/domínio ficam) e no painel
  opcional (serverless); `opencode` persistente é necessário.
- **State-only backups**: workspace *manifest+diffs+untracked pequenos*, sem `.git`/binários;
  teto `WORKSPACE_MAX_BYTES` 100MB; `MAX_*`; não copiar mídia; `.gitignore` em repos.
  OpenCode snapshot `VACUUM INTO`, retenção 100 local+remoto; 3 locais.
- **Retenção**: `BACKUP_RETENTION=100`; `WORKSPACE_RETENTION=14` (aplicado
  no serviço de backup e configurado também na origem que produz o estado).
  O arquivamento off-host (se houver) é do operador, fora deste repo.
- **Cadência**: OpenCode backup ~3–5 min (link) + snapshot; workspace horário
  (producer). Poller: long-poll contínuo, sem fila nem broker.
- **Imagens slim**: `node:22-slim`, `python:3.12-slim`, `no-cache`. `node_modules`/`.venv`
  não versionados.
- **Memória/volumes** como tabela; `browser` maior (Chromium); `opencode` DB pode crescer —
  monitorar volume; `VACUUM INTO`; limpar `shell`/`tool-output`.
- **MCPs duplicados** limpar (P1) reduz restarts; `railway` MCP local sem custo externo.
- **Custo de arquivamento off-host**: *state-only* pequeno; sem egress público
  se o destino for privado. Sem object storage extra (P2 avaliar).

## O que cortar se estourar

- Reduzir memória `browser`→1 GB (com sleep), `opencode`→512MB se cabe.
- Reduzir frequência backup/sync/archive; `WORKSPACE_RETENTION`↓; `BACKUP_RETENTION`↓.
- Sleep do painel opcional; removê-lo após paridade do mobile bridge; poller em escala 0 só se
  o bot não for usado; nunca 2 pollers para o mesmo token.
- `P2`: merge painel no `opencode`; object storage em vez de volume; sem `browser`
  quando não usado; Postgres gerenciado no menor plano.

## Cap e observabilidade

Cap US$ 20; `railway logs`; `GET /health`; `GET /api/status`; snapshots counts; backup.log;
watchdog. Sem segredos em logs.
Não iniciar produção em testes. Ver `docs/deploy.md`, `docs/security.md`.
P1 operacional não implementado aqui.
