# What happens when something fails

One row for each failure a live order can meet: what Gluons does, and the test that proves it. A test checks that every row names a test that exists. All of this is local and simulator evidence. The sandbox and staging runs are listed under P0-04 to P0-06 in the [completion plan](COMPLETION_PLAN.md).

The rule behind every row: one event has one effect or none, and Gluons never says that something is confirmed until it has read it back.

## Before the write

| Failure | What happens | Proof |
| --- | --- | --- |
| The same event arrives ten times, in any order | One run and one order for each event | `test_failure_matrix.py::test_ten_deliveries_in_any_order_make_one_order_each` |
| The worker dies before it calls the provider | Another worker finishes the write | `test_core_runtime.py::test_process_death_before_the_provider_call_retries_the_write` |
| Two workers take the same task | The second stands back, and a late first one can't save anything | `test_core_runtime.py::test_expired_run_claim_cannot_commit_over_new_claim_from_same_worker` |
| The order isn't clear | A person is asked, and nothing is guessed | `test_order_vertical.py::test_ambiguous_item_goes_to_review_and_never_guesses` |
| Two people answer an approval at the same moment | One answer is saved, and one order is written | `test_failure_matrix.py::test_two_people_answering_at_once_leave_one_answer_and_one_order` |
| The approved content changed | The old approval can't be used for it | `test_core_policy.py::test_changed_payload_cannot_use_an_earlier_approval` |
| The approval ran out | Nothing is written | `test_core_runtime.py::test_expired_approval_stops_the_run_without_writing` |
| The approver was removed, demoted or limited before the write | Their answer isn't used, and someone who may decide is asked again | `test_failure_matrix.py::test_a_yes_from_someone_who_has_lost_the_right_is_not_used` |
| The permission ran out or was changed | The write is refused | `test_core_policy.py::test_expired_policy_is_denied` |
| Several writes near the spending limit at once | Together they can't pass the limit | `test_core_policy.py::test_monthly_spend_limit_holds_under_real_concurrency` |
| Paused or cancelled while it waits | Nothing is written, even if someone approves | `test_order_vertical.py::test_pause_and_cancel_stop_a_waiting_run` |
| Paused, and the worker dies too | It stays paused, and goes on when the owner resumes it | `test_failure_matrix.py::test_a_worker_that_dies_during_a_pause_does_not_undo_the_pause` |
| The emergency stop is on | Every write is blocked until it is released | `test_core_policy.py::test_emergency_stop_blocks_everything_and_release_restores` |

## During and after the write

| Failure | What happens | Proof |
| --- | --- | --- |
| The worker dies after the provider accepted | The record is looked up, and not written twice | `test_core_runtime.py::test_process_death_after_the_provider_call_does_not_write_twice` |
| The answer got lost | The record is looked up first | `test_order_vertical.py::test_lost_response_is_recovered_by_lookup_not_a_second_write` |
| The answer got lost and the provider went down | It waits, looks the record up when the provider is back, then goes on | `test_outages.py::test_a_lost_answer_followed_by_an_outage_is_looked_up_before_anything_is_sent` |
| The record can't be read back yet | It keeps reading and never writes again | `test_failure_matrix.py::test_a_slow_readback_waits_and_never_writes_again` |
| The record differs from the approval | It is never called confirmed, and a person corrects it | `test_order_vertical.py::test_altered_write_is_caught_by_readback` |
| Two records match the lookup | Neither is trusted, and a person looks | `test_order_vertical.py::test_multiple_erp_matches_do_not_verify_or_repeat_uncertain_write` |
| No clear answer after every try | A person checks, sends again or closes it with a note | `test_recovery.py::test_a_lost_answer_is_not_called_a_failure_and_a_check_finishes_the_order` |

## Services and accounts

| Failure | What happens | Proof |
| --- | --- | --- |
| The provider refuses connections | The work waits up to a day and finishes itself, with one alert | `test_outages.py::test_an_erp_that_refuses_connections_is_waited_out_and_the_order_finishes_itself` |
| The provider is down for more than a day | A person takes over | `test_outages.py::test_after_a_day_a_person_takes_over` |
| Rate limited | The write waits, then happens once | `test_failure_matrix.py::test_a_rate_limit_delays_the_write_and_nothing_more` |
| The key was revoked | Approved work waits, and a new key for the same account finishes it | `test_recovery.py::test_a_revoked_key_pauses_the_order_and_a_new_key_finishes_it` |
| Orders arrive while the key is broken | They can be approved at once, and go out when the account is back | `test_outages.py::test_orders_that_arrive_while_the_key_is_broken_can_be_approved_at_once` |
| The mailbox is down | Mail waits, with one alert and no stopped jobs | `test_outages.py::test_a_mail_outage_is_one_alert_and_no_stopped_job` |
| Google access ended after mail was found | That mail is kept until the owner reconnects | `test_outages.py::test_mail_already_found_waits_for_the_owner_to_reconnect` |
| A worker dies between pages of mail | The page is read again, and no message is lost | `test_gmail_sync.py::test_a_worker_that_dies_between_pages_loses_no_message_and_repeats_no_order` |
| A background job runs out of tries | An incident says so, and the owner can run it again once | `test_recovery.py::test_a_stopped_job_runs_again_once_and_a_second_stop_is_a_new_incident` |

## Choices worth knowing

- A permission signed by an owner stays valid when that person leaves, because the business gave it. Another owner can end it at any time.
- A person who loses the right to approve also loses answers that haven't been used yet. Finished writes stay as they are.
