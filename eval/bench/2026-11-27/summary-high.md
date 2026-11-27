# Model benchmark, 2026-11-27 (effort high)

| Suite | Cell | Model reported | Runs | Agreement (mean) | Range | Format ok | Needs you | Errors | Seconds/call | Tokens in/call | Tokens out/call | Cost/call | Cost/run |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| triage | sonnet-high | claude-sonnet-5-5 | 2 | 84.6% | 84.6%–84.6% | 100% | 0% | 0% | 9.3 | 25,000 | 756 | $0.0379 | $0.492 |
| triage | terra61-high | gpt-6.1-terra | 2 | 84.6% | 84.6%–84.6% | 100% | 0% | 0% | 12.5 | 66,270 | 314 | $0.0209 | $0.272 |
| decisions-draft | sonnet-high | claude-sonnet-5-5 | 2 | 85.5% | 80.6%–90.3% | 100% | – | 0% | 7.3 | 5,896 | 868 | $0.0192 | $0.615 |
| decisions-draft | terra61-high | gpt-6.1-terra | 2 | 83.9% | 83.9%–83.9% | 100% | – | 0% | 14.1 | 42,015 | 515 | $0.0093 | $0.296 |
