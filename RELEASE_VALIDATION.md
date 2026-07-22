# V2 Release Validation

## Completed in this build

- Repository-wide Python bytecode compilation.
- 14 deterministic pure-logic tests passed.
- 2 infrastructure integration suites were intentionally skipped because they require Redis, Streamlit, Alpaca SDK connectivity and user credentials.
- Duplicate top-level web helper definitions removed.
- Deployment defaults reviewed for one shared user ID, paper credentials and Shadow mode.
- Secret-pattern scan found no embedded Alpaca, Stripe or cloud credentials in the release tree.
- Account-wide Alpaca cancellation/liquidation calls were removed from the canonical worker.

## Not validated in this environment

- Alpaca paper order acceptance and bracket child-order behavior.
- Redis persistence against the user's deployed instance.
- Streamlit browser interaction and responsive rendering.
- Render/Docker deployment against the user's environment variables.
- Live-market profitability, fill quality, slippage or latency.

## Required first run

1. Deploy with `EXECUTION_MODE=shadow`.
2. Confirm web and worker use the same `USER_ID` and `REDIS_URL`.
3. Confirm the worker heartbeat and decision feed appear.
4. Run at least one complete regular-market session.
5. Review rejected decisions and resolved 15/30/60-minute checkpoints.
6. Move to Paper only after the telemetry is coherent.
7. Keep Live disabled until a separate human-reviewed release decision.
