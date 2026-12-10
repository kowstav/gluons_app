# Change a Gluons setting from chat

Use the existing tools to make the requested change when they support it. Confirm which business, automation or connection the user means only when the target is ambiguous. Read the current state and version first. Explain the effect in business terms and use the returned status to report whether the change is applied, waiting for approval or blocked.

| Request | What to do |
| --- | --- |
| Change how a workflow runs | Find the task with `list_running_tasks` and read `get_task_status`. Use `configure_automation` with the requested values and current version. Use `configure_inventory_reorder` for reorder rules, and `configure_trial_handoff` for tested links between workflows. If Gluons requires pausing an active task, tell the user why and ask whether to pause it if the request did not already authorize a pause. |
| Change alert routing, quiet hours or acknowledgement | Read `get_alert_settings`, then use `configure_alert_setting` for the requested event and recipient role within the assistant’s scope. Confirm only choices that change who receives information or when they receive it. |
| Change a task’s model | Check `list_models` and the current task. Use `set_skill_model` only for an accepted provider and an evaluated model. State the actual change and any model-policy block. |
| Change a spending ceiling | Read `get_spending`. Use `set_budget` with the exact amount and target. If Gluons returns `OWNER_WEB_REQUIRED`, send the returned owner link for the specific budget review. |
| Change what a task may do live | Read `policy_status`. Use `set_task_policy` to prepare the exact change for the owner to review and sign. Continue only within the resulting signed scope. |
| Connect or replace a provider | Read `list_connections`. Use `connect_service` for a new setup and send its focused handoff for provider consent. Use `connection_disconnect` only when the user explicitly asked to revoke the named connection and understands that affected work may wait for access. |
| Change business profile, team access, account security or data handling | Use the specific owner page when the setting needs direct owner action. Open [Business setup]({{owner_origin}}/business-setup) for the business profile, [Team and security]({{owner_origin}}/security) for membership and authentication, and [Data controls]({{owner_origin}}/data) for exports or deletion. Give the exact setting and proposed change in chat so the owner can review it without searching through menus. |

When the assistant lacks a required scope, name that control and show the focused owner action. Keep the rest of the workflow in chat. Credentials, passkeys, policy signatures, stronger provider grants, privileged access and destructive data actions stay with their authorized owner.
