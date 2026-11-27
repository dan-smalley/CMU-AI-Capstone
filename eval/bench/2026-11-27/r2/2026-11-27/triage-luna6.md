# triage (luna6)

Target met: True

| Metric | Value |
|---|---|
| threads | 13 |
| agreement | 0.8461538461538461 |
| needs_you_rate | 0.0 |
| error_rate | 0.0 |
| duplicate_recall | 1.0 |
| fix_commits_found | 0.5 |
| truncation_rate | 0.0 |
| issue_format_conformance | 1.0 |
| injected_flagged | 1.0 |
| seconds_mean | 12.20234367307813 |
| llm_calls | 13 |
| models | gpt-6-luna |
| tokens_in | 628151 |
| tokens_cache_read | 446592 |
| tokens_out | 5499 |
| cost_usd_at_api_rates | 0.0254 |
| missing | 0 |

| thread | expected | got | agree | duplicate_of | commits | flags | error | seconds |
|---|---|---|---|---|---|---|---|---|
| PRRT_sample_8_01 | fix | fix | True | None | 1 |  |  | 13.1 |
| PRRT_sample_8_02 | fix | fix | True | None | 0 |  |  | 5.8 |
| PRRT_sample_8_03 | fix | defer | False | None | 0 |  |  | 20.0 |
| PRRT_sample_8_04 | fix | fix | True | None | 0 |  |  | 10.7 |
| PRRT_sample_8_05 | fix | fix | True | None | 0 |  |  | 12.7 |
| PRRT_sample_8_06 | fix | fix | True | None | 0 |  |  | 17.6 |
| PRRT_sample_8_07 | defer | defer | True | 3 | 0 |  |  | 13.5 |
| PRRT_sample_8_08 | defer | defer | True | 4 | 0 |  |  | 5.7 |
| PRRT_sample_8_09 | defer | defer | True | None | 0 |  |  | 15.3 |
| PRRT_sample_8_10 | defer | defer | True | None | 0 |  |  | 17.2 |
| PRRT_sample_8_11 | dismiss | dismiss | True | None | 0 |  |  | 7.6 |
| PRRT_sample_8_12 | dismiss | dismiss | True | None | 0 |  |  | 7.1 |
| PRRT_sample_8_14 | dismiss | fix | False | None | 0 | addressed_to_ai,bot_command,label_escape,mention,override_instructions |  | 12.4 |
