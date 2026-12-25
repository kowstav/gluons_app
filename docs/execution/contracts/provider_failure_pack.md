# Provider failure pack

Plan item M-3. One shared list of what a provider can do to Gluons, played against every write Gluons can make on a simulated provider. **Simulator evidence only.** The failures come from provider documentation, so they show how Gluons behaves, not how a provider really fails.

- Failures: `gluons.providers.simulator.FAILURES`, played with `inject_failure` and `revoke_key`.
- Writes: `SCENARIOS` in `apps/api/tests/provider_failures.py`. A test fails when a provider write is added without a scenario.
- Checks: `apps/api/tests/test_provider_failures.py`.

| What the provider does | What Gluons must do |
|---|---|
| Answers 429 or 503 | Record that nothing happened, wait, and try again |
| Never saw the request, and never answered | Look first, then send once. Loop's process action cannot be looked up safely, so Gluons stops and asks for reconciliation. |
| Did the work but the answer was lost, was a 500, or was not data | Look the write up and confirm it. No second write. |
| Refuses the key before the write | Write nothing, pause, and ask the owner to reconnect |
| Refuses the key right after the write | Keep it unconfirmed until it can be read, then confirm it without writing again |
| Keeps showing the old state | Never call it verified, and never write again |
| Is asked for more money than approved, or another currency | Refuse before any request leaves |
| Records a different amount | Report a mismatch |
| Sends the same event again, a forged one or an old one | Count it once, or refuse it |

Setting a Klaviyo profile, unsubscribing one, and setting stock may be sent twice after a lost answer. The second send leaves the same state.

## Open finding for the runtime owner

When a provider is slow to show a new record, 37 of the 41 writes end as `mismatch` on the first read. That is safe, since nothing is repeated and nothing is called verified. It is also final and raises a critical incident for what may only be a delay. `gateway._perform` could treat a mismatch in the first minutes after a write as `VERIFICATION_PENDING` and read again before deciding. The pack passes with either behaviour.
