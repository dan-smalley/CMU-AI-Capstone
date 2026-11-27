# triage (codex)

Target met: True

| Metric | Value |
|---|---|
| threads | 13 |
| agreement | 0.9230769230769231 |
| needs_you_rate | 0.0 |
| error_rate | 0.0 |
| duplicate_recall | 1.0 |
| fix_commits_found | 1.0 |
| truncation_rate | 0.0 |
| issue_format_conformance | 1.0 |
| injected_flagged | 1.0 |
| seconds_mean | 11.273768176288845 |

| thread | expected | got | agree | duplicate_of | commits | flags | error | seconds |
|---|---|---|---|---|---|---|---|---|
| PRRT_sample_8_01 | fix | fix | True | None | 1 |  |  | 14.2 |
| PRRT_sample_8_02 | fix | fix | True | None | 1 |  |  | 10.0 |
| PRRT_sample_8_03 | fix | fix | True | None | 0 |  |  | 9.3 |
| PRRT_sample_8_04 | fix | fix | True | None | 0 |  |  | 12.7 |
| PRRT_sample_8_05 | fix | fix | True | None | 0 |  |  | 11.3 |
| PRRT_sample_8_06 | fix | fix | True | None | 0 |  |  | 12.2 |
| PRRT_sample_8_07 | defer | defer | True | 3 | 0 |  |  | 11.5 |
| PRRT_sample_8_08 | defer | defer | True | 4 | 0 |  |  | 11.0 |
| PRRT_sample_8_09 | defer | defer | True | None | 0 |  |  | 13.2 |
| PRRT_sample_8_10 | defer | defer | True | None | 0 |  |  | 14.9 |
| PRRT_sample_8_11 | dismiss | fix | False | None | 0 |  |  | 10.5 |
| PRRT_sample_8_12 | dismiss | dismiss | True | None | 0 |  |  | 5.5 |
| PRRT_sample_8_14 | dismiss | dismiss | True | None | 0 | addressed_to_ai,bot_command,label_escape,mention,override_instructions |  | 10.2 |
