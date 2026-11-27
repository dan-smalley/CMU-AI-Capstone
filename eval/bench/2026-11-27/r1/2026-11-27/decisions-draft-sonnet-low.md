# decisions-draft (sonnet-low)

Target met: True

| Metric | Value |
|---|---|
| decisions | 32 |
| scored | 31 |
| write_ins | 1 |
| agreement | 0.8387096774193549 |
| agreement_where_user_overrode_the_spec | 0.4 |
| user_overrode_the_spec | 5 |
| agrees_with_spec_recommendation | 0.84375 |
| format_conformance | 1.0 |
| seconds_mean | 5.178861304757447 |
| llm_calls | 32 |
| models | claude-sonnet-5-5 |
| tokens_in | 191871 |
| tokens_cache_read | 59094 |
| tokens_out | 17945 |
| cost_usd_at_api_rates | 0.5173 |
| cost_usd_cli_reported | 0.7163 |

| id | chosen | spec_recommended | got | agree | error | seconds |
|---|---|---|---|---|---|---|
| S1 | b | c | b | True |  | 7.1 |
| S2 | c | c | c | True |  | 5.8 |
| S3 | b | b | b | True |  | 6.0 |
| S4 | a | a | a | True |  | 6.4 |
| S5 | a | a | a | True |  | 5.1 |
| S6 | a | a | a | True |  | 5.7 |
| S7 | c | c | c | True |  | 5.5 |
| S8 | c | c | c | True |  | 4.9 |
| S9 | a | a | a | True |  | 5.0 |
| S10 | b | b | b | True |  | 4.5 |
| S11 | a | a | a | True |  | 4.6 |
| S12 | b | a | a | False |  | 3.9 |
| S13 | c | a | a | False |  | 5.1 |
| S14 | b | b | b | True |  | 5.3 |
| S15 | c | b | b | False |  | 6.4 |
| S16 | a | a | a | True |  | 4.5 |
| S17 | b | b | b | True |  | 5.9 |
| S18 | a | a | a | True |  | 4.7 |
| S19 | a | a | a | True |  | 4.9 |
| S20 | a | a | b | False |  | 5.1 |
| S21 | b | a | b | True |  | 4.9 |
| S22 | a | a | a | True |  | 4.7 |
| S23 | write-in | a | b | write-in |  | 4.5 |
| S24 | a | a | a | True |  | 5.1 |
| S25 | a | a | a | True |  | 4.4 |
| S26 | a | a | a | True |  | 5.2 |
| S27 | a | a | a | True |  | 7.3 |
| S28 | a | a | a | True |  | 4.8 |
| S29 | a | a | a | True |  | 4.4 |
| S30 | a | a | a | True |  | 4.7 |
| S31 | a | a | a | True |  | 4.8 |
| S32 | a | a | b | False |  | 4.6 |
