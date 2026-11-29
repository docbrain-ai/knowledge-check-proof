---
knowledge: 1
id: 'c2h86j22acv0'
kind: 'decision'
title: 'The retry wait cap moves from src/retry.py to the scheduler'
supersedes: 'aepc15nm796d'
---
The scheduler now caps every wait it hands out, for all callers at once, so src/retry.py no longer needs its own cap.
