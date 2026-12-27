# Agent notes

Entry for make.fun `predicted-perps-week-01` (free, $100 top 25,
deadline 2027-01-02T23:48Z). Scoring: annualized MPPM(gamma=10) on
daily equity splits; paid places need MPPM > 0; one liquidation puts
the entry on the floor.

Hard gates: fresh agent (genesis >= 2026-12-26T18:30Z, zero
pre-window fills), custom display name + avatar, crypto perps only,
>= 10 window fills, >= 80% of accepted orders tagged
`mf1.<commit8>.<n>`, `PREDICTED.json` bind receipt at repo root.

Do not change the submitted commit after race orders start: earlier
orders would stop matching the tag. The bot reads its key and the
pinned commit8 from the environment; state/log files live outside
this repo so restarts keep the order counter monotonic.
