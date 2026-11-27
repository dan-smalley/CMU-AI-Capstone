# Model benchmark, 2026-11-27 (effort low)

| Suite | Cell | Model reported | Runs | Agreement (mean) | Range | Format ok | Needs you | Errors | Seconds/call | Tokens in/call | Tokens out/call | Cost/call | Cost/run |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| triage | terra61-low | gpt-6.1-terra | 2 | 88.5% | 84.6%–92.3% | 100% | 0% | 0% | 10.9 | 56,066 | 268 | $0.0187 | $0.243 |
| triage | sonnet-low | claude-sonnet-5-5 | 2 | 84.6% | 84.6%–84.6% | 100% | 0% | 0% | 7.1 | 19,612 | 550 | $0.0260 | $0.339 |
| decisions-draft | terra61-low | gpt-6.1-terra | 2 | 88.7% | 87.1%–90.3% | 100% | – | 0% | 12.2 | 32,922 | 437 | $0.0082 | $0.261 |
| decisions-draft | sonnet-low | claude-sonnet-5-5 | 2 | 83.9% | 83.9%–83.9% | 100% | – | 0% | 5.1 | 5,890 | 549 | $0.0160 | $0.512 |
