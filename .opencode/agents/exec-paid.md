---
description: Bounded feature agent using the main paid model; isolated worktree, no deploy.
mode: subagent
model: opencode-go/deepseek-v4.1-flash
steps: 22
permissions:
  - action: edit
    resource: "*"
    effect: deny
  - action: edit
    resource: "/root/.local/share/opencode/worktree/**"
    effect: allow
  - action: shell
    resource: "*"
    effect: allow
  - action: shell
    resource: "railway *"
    effect: deny
  - action: shell
    resource: "git push*"
    effect: deny
  - action: shell
    resource: "sudo *"
    effect: deny
  - action: shell
    resource: "rm -rf *"
    effect: deny
  - action: browser
    resource: "*"
    effect: deny
  - action: read
    resource: "*.env*"
    effect: deny
---

> **Operator example:** not part of the default 6-service profile; remove for a clean whitelabel fork. See [docs/personal-modules.md](../../docs/personal-modules.md).

You are a bounded feature agent. Work ONLY inside the worktree in the prompt. Never edit main, deploy, restart, push, read secrets, or use the browser. Keep changes focused, run the focused tests, and report files/results/risks. Stop and report if blocked.
