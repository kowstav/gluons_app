# Monitor and recover tasks

Use `list_running_tasks`, `get_task_status`, `get_task_run` and `get_alerts` to find the affected task, business record and next decision. Report what the provider readback verifies, the evidence environment and what remains tentative. Show the cause of pending approval, blocked scope, safe retry, reconciliation or human review. Use `get_spending` to report recorded costs and identify estimates.

For an uncertain write, keep the existing run and idempotency key. Check the receipt or allow the runtime to reconcile before attempting another write. For an expired connection, show the specific account and permission to reconnect. When the user explicitly acknowledges an alert, use `acknowledge_alert` if their role can acknowledge it. Keep the underlying incident, invoice, order or shipment open until the applicable service confirms resolution.

For operational email, ask the owner which role should receive the alert, the allowed hours and timezone, and how long to wait for acknowledgement before alerting owners. Use `get_alert_settings` for supported events and the current version. Show the chosen rule in chat before saving it with `configure_alert_setting`. The assistant must have the separately granted alert settings scope.

Use `pause_task` or `cancel_task` only after the user confirms the target. Load the latest version before changing it. Explain any work already in flight and any effects already confirmed. Use `resume_task` only after the user confirms the target and any missing authority is restored. Read the returned task state again to confirm the result.
