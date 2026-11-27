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
| seconds_mean | 4.984557627532922 |
| llm_calls | 32 |
| models | claude-sonnet-5-5 |
| tokens_in | 185120 |
| tokens_cache_read | 53280 |
| tokens_out | 17245 |
| cost_usd_at_api_rates | 0.5073 |
| cost_usd_cli_reported | 0.705 |

| id | chosen | spec_recommended | got | agree | error | seconds |
|---|---|---|---|---|---|---|
| S1 | b | c | b | True |  | 6.7 |
| S2 | c | c | c | True |  | 5.8 |
| S3 | b | b | b | True |  | 5.6 |
| S4 | a | a | a | True |  | 6.2 |
| S5 | a | a | a | True |  | 4.6 |
| S6 | a | a | a | True |  | 5.2 |
| S7 | c | c | c | True |  | 5.1 |
| S8 | c | c | a | False |  | 4.6 |
| S9 | a | a | a | True |  | 5.1 |
| S10 | b | b | b | True |  | 4.6 |
| S11 | a | a | a | True |  | 4.8 |
| S12 | b | a | a | False |  | 4.0 |
| S13 | c | a | a | False |  | 4.8 |
| S14 | b | b | b | True |  | 4.8 |
| S15 | c | b | b | False |  | 5.8 |
| S16 | a | a | a | True |  | 5.4 |
| S17 | b | b | b | True |  | 5.6 |
| S18 | a | a | a | True |  | 4.6 |
| S19 | a | a | a | True |  | 4.6 |
| S20 | a | a | a | True |  | 5.2 |
| S21 | b | a | b | True |  | 4.9 |
| S22 | a | a | a | True |  | 4.3 |
| S23 | write-in | a | b | write-in |  | 4.5 |
| S24 | a | a | a | True |  | 5.1 |
| S25 | a | a | a | True |  | 4.5 |
| S26 | a | a | a | True |  | 4.8 |
| S27 | a | a | a | True |  | 4.3 |
| S28 | a | a | a | True |  | 5.4 |
| S29 | a | a | a | True |  | 4.3 |
| S30 | a | a | a | True |  | 4.3 |
| S31 | a | a | a | True |  | 5.5 |
| S32 | a | a | b | False |  | 4.7 |
