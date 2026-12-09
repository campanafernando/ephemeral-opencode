# <BOT_NAME> — knowledge (template)

- Front: `finance` · session: `<SESSION_ID>`
- <FRONT_FACTS: generic service/runbook facts for this deployment only>
- Health: check the service `/health` (or `/ready`) endpoint; never paste
  tokens or personal data into a reply or log excerpt.
- Memory keys: use a `finance_` prefix, e.g. `finance_current_task = <1 sentence>`.

Keep-local originals (business strategy, platform/price notes) live outside
this repo and are mounted via BOT_PERSONA_FILE / BOT_KNOWLEDGE_FILE.
