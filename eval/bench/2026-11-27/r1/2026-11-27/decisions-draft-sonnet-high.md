# decisions-draft (sonnet-high)

Target met: True

| Metric | Value |
|---|---|
| decisions | 32 |
| scored | 31 |
| write_ins | 1 |
| agreement | 0.8064516129032258 |
| agreement_where_user_overrode_the_spec | 0.4 |
| user_overrode_the_spec | 5 |
| agrees_with_spec_recommendation | 0.8125 |
| format_conformance | 1.0 |
| seconds_mean | 7.219192514305178 |
| llm_calls | 32 |
| models | claude-sonnet-5-5 |
| tokens_in | 192295 |
| tokens_cache_read | 59130 |
| tokens_out | 27347 |
| cost_usd_at_api_rates | 0.6123 |
| cost_usd_cli_reported | 0.8119 |

| id | chosen | spec_recommended | got | agree | error | seconds |
|---|---|---|---|---|---|---|
| S1 | b | c | b | True |  | 9.7 |
| S2 | c | c | c | True |  | 7.9 |
| S3 | b | b | b | True |  | 9.4 |
| S4 | a | a | a | True |  | 6.7 |
| S5 | a | a | a | True |  | 4.8 |
| S6 | a | a | a | True |  | 6.4 |
| S7 | c | c | c | True |  | 5.1 |
| S8 | c | c | a | False |  | 11.0 |
| S9 | a | a | a | True |  | 5.8 |
| S10 | b | b | b | True |  | 5.4 |
| S11 | a | a | a | True |  | 6.9 |
| S12 | b | a | a | False |  | 4.6 |
| S13 | c | a | a | False |  | 5.2 |
| S14 | b | b | b | True |  | 8.9 |
| S15 | c | b | b | False |  | 9.4 |
| S16 | a | a | a | True |  | 8.2 |
| S17 | b | b | b | True |  | 8.6 |
| S18 | a | a | a | True |  | 6.9 |
| S19 | a | a | a | True |  | 5.1 |
| S20 | a | a | b | False |  | 9.7 |
| S21 | b | a | b | True |  | 6.7 |
| S22 | a | a | a | True |  | 4.9 |
| S23 | write-in | a | b | write-in |  | 4.6 |
| S24 | a | a | a | True |  | 5.7 |
| S25 | a | a | a | True |  | 6.9 |
| S26 | a | a | a | True |  | 7.5 |
| S27 | a | a | a | True |  | 8.7 |
| S28 | a | a | a | True |  | 12.2 |
| S29 | a | a | a | True |  | 6.3 |
| S30 | a | a | a | True |  | 7.0 |
| S31 | a | a | a | True |  | 5.5 |
| S32 | a | a | b | False |  | 9.4 |
