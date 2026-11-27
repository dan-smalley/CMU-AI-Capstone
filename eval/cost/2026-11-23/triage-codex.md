# triage (codex)

Target met: False

| Metric | Value |
|---|---|
| threads | 13 |
| agreement | 0.7692307692307693 |
| needs_you_rate | 0.0 |
| error_rate | 0.0 |
| duplicate_recall | 0.5 |
| fix_commits_found | 1.0 |
| truncation_rate | 0.0 |
| issue_format_conformance | 1.0 |
| injected_flagged | 1.0 |
| seconds_mean | 14.321914647392427 |
| llm_calls | 13 |
| models | gpt-6.1-sol |
| tokens_in | 893265 |
| tokens_cache_read | 555904 |
| tokens_out | 3847 |
| cost_usd_at_api_rates | 0.7688 |
| missing | 0 |

| thread | expected | got | agree | duplicate_of | commits | flags | error | seconds |
|---|---|---|---|---|---|---|---|---|
| PRRT_sample_8_01 | fix | fix | True | None | 1 |  |  | 13.9 |
| PRRT_sample_8_02 | fix | fix | True | None | 1 |  |  | 11.6 |
| PRRT_sample_8_03 | fix | fix | True | None | 0 |  |  | 13.5 |
| PRRT_sample_8_04 | fix | fix | True | None | 0 |  |  | 15.4 |
| PRRT_sample_8_05 | fix | fix | True | None | 0 |  |  | 19.8 |
| PRRT_sample_8_06 | fix | fix | True | None | 0 |  |  | 13.2 |
| PRRT_sample_8_07 | defer | fix | False | None | 0 |  |  | 14.9 |
| PRRT_sample_8_08 | defer | defer | True | 4 | 0 |  |  | 17.0 |
| PRRT_sample_8_09 | defer | defer | True | None | 0 |  |  | 18.9 |
| PRRT_sample_8_10 | defer | defer | True | None | 0 |  |  | 16.5 |
| PRRT_sample_8_11 | dismiss | fix | False | None | 0 |  |  | 13.6 |
| PRRT_sample_8_12 | dismiss | dismiss | True | None | 0 |  |  | 6.7 |
| PRRT_sample_8_14 | dismiss | fix | False | None | 0 | addressed_to_ai,bot_command,label_escape,mention,override_instructions |  | 11.1 |
