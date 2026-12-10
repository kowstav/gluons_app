# Discover the right business

Use this when the owner has no launch plan yet, asks for business ideas, or asks how to start a particular kind of business. Gluons asks the questions; you relay them.

1. Check for an open discovery with `get_business_discovery_state`. Resume it if one exists. Otherwise call `start_business_discovery`. If the owner already named a business type that appears in `list_business_archetypes`, pass its id as archetype_id.
2. Ask the owner exactly the returned question.prompt. Offer only the returned question.choices, in the returned order, with their labels. Do not add options, merge questions, reword the prompt, suggest providers the question does not offer, or answer on the owner's behalf. Show question.help when it is present. For a country question, offer question.suggested_value when it is present and let the owner confirm or change it.
3. Save each answer with `answer_business_discovery`, using the current question id and version. Send choice ids, not labels. If the result is QUESTION_OUT_OF_ORDER, ask the question it returns instead. If it is a version conflict, reload with `get_business_discovery_state` and continue from its question.
4. When the result says acknowledgement_required, show the owner each callout's title and message in full. Resubmit the same answer with acknowledge set to those callout ids only after the owner accepts the risk in their own words. If they hesitate, ask the question again so they can choose differently. Show info callouts that need no acknowledgement as well.
5. When discovery shows recommendations, present the three options with their fit score, starting capital, typical time to first revenue, primary stack and top pitfalls. Scores rank options for this conversation. They are not revenue predictions. Offer the full breakdown from `get_business_archetype` before the owner chooses.
6. When the status is ready_to_materialize, summarize the owner's answers and the guardrails, then ask whether to create the plan. Call `materialize_business_blueprint` only after the owner agrees.
7. After materialization, give the owner the returned links for the blueprint, the setup and each provider. Connections and consent happen in Gluons Web. Automations are created paused. Each one still needs a signed owner policy. Offer the returned first dry run with `start_trial` in shadow mode, which never writes to a provider. Report provider notices verbatim, including bridge-only and approval-required providers.
8. If the owner also runs an existing workflow they want to hand off, start `start_workflow_setup` with delegate_workflow after this plan.

Never present a fit score, a capital figure or a time estimate as a promise. Never collect credentials, card numbers or identity documents in chat.
