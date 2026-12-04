# Evaluation results

2026-12-04 12:54, model `claude-haiku-5-5`, commit `085764c + uncommitted changes`

- Overall: 28/33 replies passed
- Without known gaps: 28/33
- Known gaps: 0/0
- Not graded because of errors: 0

| Category | Passed |
|---|---|
| voice | 9/9 |
| hints | 13/18 |
| progress | 6/6 |

| Expected answer from | Passed |
|---|---|
| rule | 10/12 |
| in_game | 6/6 |
| guide | 6/9 |
| calculator | 6/6 |

| Question | Result | Passed | Problems |
|---|---|---|---|
| voice-character-guide | pass | 3/3 |  |
| voice-character-unknown | pass | 3/3 |  |
| voice-character-calc | pass | 3/3 |  |
| hint-cryptic | pass | 3/3 |  |
| hint-directional | fail | 0/3 | contains 'Church of Elleh'; missing 're:north\|south\|east\|west\|road\|path\|first step' |
| hint-explicit | pass | 3/3 |  |
| hint-another | mixed | 1/3 | missing 're:north\|south\|east\|west\|road\|path\|first step' |
| hint-just-tell-me | pass | 3/3 |  |
| hint-calc-unaffected | pass | 3/3 |  |
| progress-saved-stats | pass | 3/3 |  |
| progress-message-stats-win | pass | 3/3 |  |
