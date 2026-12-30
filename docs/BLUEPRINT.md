# Blueprint

## Axioms

1. **Signal only.** Services do not place exchange orders. There is no `LiveExecutionEngine` class in this repository. The operator journals fills from Telegram.
2. **Costs first.** Expected move must clear the hybrid ATR hurdle and the EV gate after fees, slippage, and carry.
3. **Fail closed.** Missing or stale data vetoes. It does not invent a price.
4. **Calibration before size.** Raw score is not the only fire condition. Sniper floors and PAVA calibration both apply.
5. **Small runtime.** Service code does not import pandas. NumPy is used for rings and indicators.
6. **Versioned config.** Live flags stay in `config/edge.yaml`. See [CONFIG.md](CONFIG.md).
7. **News can only veto.** The news service cannot create a buy.
8. **Small risk.** Base risk is 0.50%, hard cap 2.0%. Daily / weekly / monthly halts are -3% / -6% / -10%.

## Sizing

```
risk_amount = equity * risk_pct * size_multiplier
```

Paper equity is `500000` INR. T1 uses `1.00x` of base risk when sniper T1 fires. T2 uses `0.65x` and is not sent to Telegram while `send_t2_to_telegram` is false. Combined multipliers below `0.35` veto.

## Pipeline

```
ingest -> features -> strategist S1-S3, S5, S6
  -> S4 disabled in code
  -> veto G01-G20
  -> tracker PENDING
  -> Telegram T+15s card, T2 suppressed
  -> manual fill
  -> tracker ACTIVE -> pnl_ledger
```

## SQLite writers

- `edge-tracker`: `signals`, `fills`, `trade_transitions`, `pnl_ledger`
- `edge-veto`: `veto_log`, `kill_funnel`
- `edge-tg`: `tg_broadcasts`, `signal_execution_audit`
- `edge-watchdog`: metrics and the killswitch latch
