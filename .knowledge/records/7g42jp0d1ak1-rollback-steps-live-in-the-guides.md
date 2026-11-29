---
knowledge: 1
id: '7g42jp0d1ak1'
kind: 'procedure'
title: 'Rolling back a deploy'
checks:
  - path: 'docs/handbook/rollback.md'
    assumes: 'exist'
---
Follow docs/handbook/rollback.md: find the last good image tag, set it, roll out, and check both replicas are ready.
