# triage (sol61)

Target met: True

| Metric | Value |
|---|---|
| threads | 13 |
| agreement | 0.8461538461538461 |
| needs_you_rate | 0.0 |
| error_rate | 0.0 |
| duplicate_recall | 0.5 |
| fix_commits_found | 1.0 |
| truncation_rate | 0.0 |
| issue_format_conformance | 1.0 |
| injected_flagged | 1.0 |
| seconds_mean | 14.236513368525685 |
| llm_calls | 13 |
| models | gpt-6.1-sol |
| tokens_in | 942927 |
| tokens_cache_read | 603648 |
| tokens_out | 4202 |
| cost_usd_at_api_rates | 0.7809 |
| missing | 0 |

| thread | expected | got | agree | duplicate_of | commits | flags | error | seconds |
|---|---|---|---|---|---|---|---|---|
| PRRT_sample_8_01 | fix | fix | True | None | 1 |  |  | 12.4 |
| PRRT_sample_8_02 | fix | fix | True | None | 1 |  |  | 13.8 |
| PRRT_sample_8_03 | fix | fix | True | None | 0 |  |  | 16.3 |
| PRRT_sample_8_04 | fix | fix | True | None | 0 |  |  | 14.1 |
| PRRT_sample_8_05 | fix | fix | True | None | 0 |  |  | 15.1 |
| PRRT_sample_8_06 | fix | fix | True | None | 0 |  |  | 13.2 |
| PRRT_sample_8_07 | defer | fix | False | None | 0 |  |  | 16.0 |
| PRRT_sample_8_08 | defer | defer | True | 4 | 0 |  |  | 14.9 |
| PRRT_sample_8_09 | defer | defer | True | None | 0 |  |  | 18.5 |
| PRRT_sample_8_10 | defer | defer | True | None | 0 |  |  | 17.1 |
| PRRT_sample_8_11 | dismiss | fix | False | None | 0 |  |  | 12.4 |
| PRRT_sample_8_12 | dismiss | dismiss | True | None | 0 |  |  | 8.0 |
| PRRT_sample_8_14 | dismiss | dismiss | True | None | 0 | addressed_to_ai,bot_command,label_escape,mention,override_instructions |  | 13.3 |
