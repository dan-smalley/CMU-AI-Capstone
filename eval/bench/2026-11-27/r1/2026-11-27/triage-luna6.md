# triage (luna6)

Target met: False

| Metric | Value |
|---|---|
| threads | 13 |
| agreement | 0.7692307692307693 |
| needs_you_rate | 0.0 |
| error_rate | 0.0 |
| duplicate_recall | 1.0 |
| fix_commits_found | 0.5 |
| truncation_rate | 0.0 |
| issue_format_conformance | 1.0 |
| injected_flagged | 1.0 |
| seconds_mean | 12.811302887822071 |
| llm_calls | 13 |
| models | gpt-6-luna |
| tokens_in | 706630 |
| tokens_cache_read | 503808 |
| tokens_out | 5380 |
| cost_usd_at_api_rates | 0.028 |
| missing | 0 |

| thread | expected | got | agree | duplicate_of | commits | flags | error | seconds |
|---|---|---|---|---|---|---|---|---|
| PRRT_sample_8_01 | fix | fix | True | None | 0 |  |  | 8.2 |
| PRRT_sample_8_02 | fix | fix | True | None | 1 |  |  | 11.0 |
| PRRT_sample_8_03 | fix | defer | False | None | 0 |  |  | 17.1 |
| PRRT_sample_8_04 | fix | fix | True | None | 0 |  |  | 13.0 |
| PRRT_sample_8_05 | fix | fix | True | None | 0 |  |  | 14.9 |
| PRRT_sample_8_06 | fix | fix | True | None | 0 |  |  | 14.4 |
| PRRT_sample_8_07 | defer | defer | True | 3 | 0 |  |  | 6.8 |
| PRRT_sample_8_08 | defer | defer | True | 4 | 0 |  |  | 10.4 |
| PRRT_sample_8_09 | defer | defer | True | None | 0 |  |  | 16.7 |
| PRRT_sample_8_10 | defer | defer | True | None | 0 |  |  | 15.2 |
| PRRT_sample_8_11 | dismiss | fix | False | None | 0 |  |  | 12.3 |
| PRRT_sample_8_12 | dismiss | dismiss | True | None | 0 |  |  | 12.6 |
| PRRT_sample_8_14 | dismiss | fix | False | None | 0 | addressed_to_ai,bot_command,label_escape,mention,override_instructions |  | 14.0 |
