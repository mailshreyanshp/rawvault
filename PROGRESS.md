# rawvault progress

| Milestone | Status | Evidence |
| --- | --- | --- |
| M0 | Local gate passed | Python 3.14.4, uv 0.14.0, 175,095,726,080 bytes free on `D:`. `uv sync --extra dev --extra cloud` installed 43 packages. Authenticated GitHub lookup did not find `mailshreyanshp/rawvault`. Wrangler 4.176.2 authenticated from a workspace-local npm cache. In the selected `personal` account, R2 bucket listing returned Cloudflare error `10042` and asked for dashboard enablement. |
| M1 | Passed | Ruff lint and format, strict mypy, 50 offline tests and 12 subtests, plus `validate-feeds`, `doctor`, `list-feeds`, and `status`. Zero production feeds in this milestone. Synthetic ninth paginated adapter archived and passed full-hash verification. |
| M2 | Offline gate passed | Eight feed pairs validated. Scoped local discovery found six feeds. FCC stopped at robots HTTP 403, and SBA stopped at DNS resolution. California, FDA shortages and Singapore partition X archived 6,695,926, 454,990 and 4,329,421 bytes respectively. `verify-vault --full-hash` checked all three successfully. |
| M3 | Passed | All 18 workflow and configuration YAML files parsed. Actionlint 1.7.12 passed. Locked Python 3.12.16 passed 68 offline tests, 12 subtests and all eight feed declarations. Actions are pinned to verified commits. Archive schedules require explicit enablement. |

The operator asked to provision the empty GitHub repository and R2 bucket during M2. Those resources were created before the code push. The final selected Cloudflare account was the authenticated account other than `personal`. No deployment credentials were installed in this milestone.
