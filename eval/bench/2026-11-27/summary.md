# Model benchmark, 2026-11-27 (effort medium)

| Suite | Cell | Model reported | Runs | Agreement (mean) | Range | Format ok | Needs you | Errors | Seconds/call | Tokens in/call | Tokens out/call | Cost/call | Cost/run |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| triage | opus | claude-opus-5-5 | 2 | 84.6% | 84.6%–84.6% | 100% | 4% | 0% | 9.1 | 24,602 | 628 | $0.0745 | $0.969 |
| triage | sonnet | claude-sonnet-5-5 | 2 | 84.6% | 84.6%–84.6% | 100% | 0% | 0% | 7.7 | 20,914 | 595 | $0.0279 | $0.362 |
| triage | sol61 | gpt-6.1-sol | 2 | 84.6% | 84.6%–84.6% | 100% | 0% | 0% | 14.1 | 73,442 | 325 | $0.0579 | $0.753 |
| triage | luna6 | gpt-6-luna | 2 | 80.8% | 76.9%–84.6% | 100% | 0% | 0% | 12.5 | 51,337 | 418 | $0.0021 | $0.027 |
| triage | terra61 | gpt-6.1-terra | 2 | 80.8% | 76.9%–84.6% | 100% | 0% | 0% | 12.1 | 61,485 | 295 | $0.0182 | $0.236 |
| triage | haiku | claude-haiku-5-5 | 2 | 76.9% | 76.9%–76.9% | 100% | 0% | 0% | 8.6 | 24,397 | 1,169 | $0.0020 | $0.026 |
| decisions-draft | sol61 | gpt-6.1-sol | 2 | 90.3% | 87.1%–93.5% | 100% | – | 0% | 16.2 | 33,113 | 588 | $0.0300 | $0.961 |
| decisions-draft | terra61 | gpt-6.1-terra | 2 | 90.3% | 90.3%–90.3% | 100% | – | 0% | 12.8 | 34,733 | 466 | $0.0082 | $0.261 |
| decisions-draft | opus | claude-opus-5-5 | 2 | 87.1% | 87.1%–87.1% | 100% | – | 0% | 8.6 | 5,856 | 814 | $0.0385 | $1.231 |
| decisions-draft | haiku | claude-haiku-5-5 | 2 | 87.1% | 87.1%–87.1% | 100% | – | 0% | 9.5 | 6,863 | 1,461 | $0.0014 | $0.045 |
| decisions-draft | luna6 | gpt-6-luna | 2 | 87.1% | 87.1%–87.1% | 100% | – | 0% | 9.3 | 18,714 | 353 | $0.0011 | $0.037 |
| decisions-draft | sonnet | claude-sonnet-5-5 | 2 | 85.5% | 83.9%–87.1% | 100% | – | 0% | 5.2 | 5,887 | 568 | $0.0166 | $0.532 |
