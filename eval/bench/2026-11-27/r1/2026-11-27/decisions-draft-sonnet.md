# decisions-draft (sonnet)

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
| seconds_mean | 5.116377566391748 |
| llm_calls | 32 |
| models | claude-sonnet-5-5 |
| tokens_in | 185083 |
| tokens_cache_read | 41625 |
| tokens_out | 17755 |
| cost_usd_at_api_rates | 0.5403 |
| cost_usd_cli_reported | 0.7554 |

| id | chosen | spec_recommended | got | agree | error | seconds |
|---|---|---|---|---|---|---|
| S1 | b | c | b | True |  | 6.8 |
| S2 | c | c | c | True |  | 6.0 |
| S3 | b | b | b | True |  | 5.6 |
| S4 | a | a | a | True |  | 6.6 |
| S5 | a | a | a | True |  | 4.7 |
| S6 | a | a | a | True |  | 4.9 |
| S7 | c | c | c | True |  | 5.4 |
| S8 | c | c | c | True |  | 4.7 |
| S9 | a | a | a | True |  | 5.0 |
| S10 | b | b | b | True |  | 5.0 |
| S11 | a | a | a | True |  | 5.2 |
| S12 | b | a | a | False |  | 3.9 |
| S13 | c | a | a | False |  | 5.5 |
| S14 | b | b | b | True |  | 5.0 |
| S15 | c | b | b | False |  | 6.0 |
| S16 | a | a | a | True |  | 5.4 |
| S17 | b | b | b | True |  | 6.1 |
| S18 | a | a | a | True |  | 4.7 |
| S19 | a | a | a | True |  | 4.9 |
| S20 | a | a | b | False |  | 5.3 |
| S21 | b | a | b | True |  | 4.3 |
| S22 | a | a | a | True |  | 5.1 |
| S23 | write-in | a | b | write-in |  | 4.7 |
| S24 | a | a | a | True |  | 5.2 |
| S25 | a | a | a | True |  | 4.8 |
| S26 | a | a | a | True |  | 4.9 |
| S27 | a | a | a | True |  | 4.1 |
| S28 | a | a | a | True |  | 5.2 |
| S29 | a | a | a | True |  | 4.5 |
| S30 | a | a | a | True |  | 4.6 |
| S31 | a | a | a | True |  | 5.0 |
| S32 | a | a | b | False |  | 4.7 |
