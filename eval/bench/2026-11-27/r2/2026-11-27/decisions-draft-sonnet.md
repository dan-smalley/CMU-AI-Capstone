# decisions-draft (sonnet)

Target met: True

| Metric | Value |
|---|---|
| decisions | 32 |
| scored | 31 |
| write_ins | 1 |
| agreement | 0.8709677419354839 |
| agreement_where_user_overrode_the_spec | 0.4 |
| user_overrode_the_spec | 5 |
| agrees_with_spec_recommendation | 0.875 |
| format_conformance | 1.0 |
| seconds_mean | 5.2915806640121446 |
| llm_calls | 32 |
| models | claude-sonnet-5-5 |
| tokens_in | 191711 |
| tokens_cache_read | 59098 |
| tokens_out | 18650 |
| cost_usd_at_api_rates | 0.5239 |
| cost_usd_cli_reported | 0.7227 |

| id | chosen | spec_recommended | got | agree | error | seconds |
|---|---|---|---|---|---|---|
| S1 | b | c | b | True |  | 6.9 |
| S2 | c | c | c | True |  | 5.8 |
| S3 | b | b | b | True |  | 5.2 |
| S4 | a | a | a | True |  | 6.5 |
| S5 | a | a | a | True |  | 4.7 |
| S6 | a | a | a | True |  | 5.9 |
| S7 | c | c | c | True |  | 5.7 |
| S8 | c | c | c | True |  | 4.8 |
| S9 | a | a | a | True |  | 5.3 |
| S10 | b | b | b | True |  | 4.9 |
| S11 | a | a | a | True |  | 4.8 |
| S12 | b | a | a | False |  | 4.3 |
| S13 | c | a | a | False |  | 5.2 |
| S14 | b | b | b | True |  | 5.5 |
| S15 | c | b | b | False |  | 6.1 |
| S16 | a | a | a | True |  | 5.5 |
| S17 | b | b | b | True |  | 6.1 |
| S18 | a | a | a | True |  | 4.4 |
| S19 | a | a | a | True |  | 4.7 |
| S20 | a | a | a | True |  | 5.5 |
| S21 | b | a | b | True |  | 4.9 |
| S22 | a | a | a | True |  | 4.7 |
| S23 | write-in | a | b | write-in |  | 4.5 |
| S24 | a | a | a | True |  | 5.4 |
| S25 | a | a | a | True |  | 4.4 |
| S26 | a | a | a | True |  | 4.9 |
| S27 | a | a | a | True |  | 7.6 |
| S28 | a | a | a | True |  | 5.6 |
| S29 | a | a | a | True |  | 4.8 |
| S30 | a | a | a | True |  | 5.1 |
| S31 | a | a | a | True |  | 4.9 |
| S32 | a | a | b | False |  | 5.0 |
