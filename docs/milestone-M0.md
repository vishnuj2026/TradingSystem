# Milestone M0 checklist (Phase 0)

As of 30 December 2026. **M0 is met: CI passed on `e8b4fcf`.** This is a snapshot: after a later
push, check the Actions page instead of this file.

M0 (implementation plan): "a toy loop driven by SimClock and a fake tick source passes events
through the bus in continuous integration, and a determinism test shows the same input gives the
same output."

## What CI has and has not run

The workflow (`.github/workflows/ci.yml`) runs ruff (`src`, `tests`), mypy (`src`) and pytest on
Ubuntu with Python 3.11 and 3.12, and on Windows with Python 3.12, on every push and pull request.
Results were read from GitHub's public API. Job logs need a login and were not read, so the number
of tests CI ran is not confirmed.

| Commit | What it is | CI |
|---|---|---|
| 6e792f7 | P0-8 | passed, all four jobs |
| b9d9a4b | 2021 to 2027 calendar files and their tests | passed, all three jobs |
| e8b4fcf | this checklist and the Phase 1 drafts; includes 079b2d2 | passed, all three jobs |
| b7ca442 | P0-7 | passed, all three jobs |
| 99b5632, 52c1f90, 3be623e, 3c49d78, 4d625d8, 01ae874, 85c45fa, 3e354ac, c1698da | earlier pushed heads | passed |
| 079b2d2, 43ce771, 8d33a30, 0f932cf, 648569d, 082f019, 03989e6, 992804a, 37a1649 | pushed together with a later commit | no run of their own; a later head passed |

Not run by CI:
- Any commit after 6e792f7, including the merge commit option in the secret scan.
- Anything with a broker, a network feed or credentials. None exists yet.

Locally, on Windows with Python 3.12, after the calendar change: 464 tests passed, ruff and mypy
were clean (before P0-8). After P0-8: 475 tests passed with the gitleaks binary, ruff and mypy
clean. Python 3.11 has only been run in CI.

## Acceptance items

"CI" is **yes** if the test was in a commit that passed CI, and **no** if it has not been run there.
Test names are in `tests/`, in the file named at the start of each section.

### M0 itself

| Item | Test | CI |
|---|---|---|
| Fake ticks pass through the bus and a timer fires at its simulated time | `test_engine.py::test_ticks_pass_through_the_bus_and_a_timer_fires_at_its_simulated_time` | yes |
| Same input gives the same output | `golden_replay/test_determinism.py::test_the_same_input_gives_the_same_events` | yes |

### P0-1 tooling (`test_architecture.py`)

| Item | Test | CI |
|---|---|---|
| Every package imports | `test_package_imports` | yes |
| The tree obeys the dependency rules; forbidden imports fail | `test_every_module_has_an_allow_list_entry_and_obeys_it`, `test_forbidden_imports_fail` | yes |
| A package with no allow-list entry fails | `test_forbidden_imports_fail` | yes |
| `Mode` comparison or `datetime.now()` in tools/ fails | `test_mode_comparisons_fail_outside_app`, `test_system_time_fails` | yes |
| No module outside app/ compares `Mode` | `test_only_app_branches_on_mode` | yes |
| Only RealClock reads the system time | `test_nothing_reads_the_system_time`, `test_only_real_clock_may_read_system_time` | yes |
| `Asia/Kolkata` loads | `test_exchange_time_zone_loads` | yes |

### P0-2 event bus (`test_bus.py`)

| Item | Test | CI |
|---|---|---|
| FIFO order; nested publish delivered afterwards | `test_events_are_delivered_fifo_across_types`, `test_nested_publish_is_delivered_after_the_current_event` | yes |
| Base-class subscriber receives subclasses | `test_subclass_events_reach_base_subscribers_in_subscription_order` | yes |
| Non-critical failure is logged, others run | `test_non_critical_failure_is_logged_and_others_still_run` | yes |
| Critical failure: alert, callback, dispatch continues | `test_critical_failure_logs_alerts_and_calls_the_fault_callback` | yes |
| One alert per handler until reset | `test_one_alert_per_handler_until_reset` | yes |
| Two failing handlers raise one alert each | `test_each_failing_critical_handler_raises_its_own_alert` | yes |
| No loop on the bus's own alert | `test_failure_while_handling_the_bus_alert_raises_no_second_alert` | yes |
| A raising fault callback is logged, dispatch continues | `test_fault_callback_that_raises_is_logged_and_dispatch_continues` | yes |
| Exceeding maximum depth is a fault | `test_exceeding_max_depth_is_a_fault_and_is_not_silent`, `test_a_full_queue_enters_the_faulted_state` | yes |
| Identical runs, identical sequence | `test_two_identical_runs_deliver_an_identical_sequence` | yes |
| Faulted: only critical handlers receive | `test_non_critical_handlers_get_nothing_after_a_critical_failure`, `test_critical_handlers_still_get_events_while_faulted` | yes |
| Stays faulted until reset | `test_a_raising_fault_callback_leaves_the_bus_faulted`, `test_the_bus_stays_faulted_until_every_source_is_reset` | yes |
| A non-critical failure alone changes nothing | `test_a_non_critical_failure_alone_does_not_change_delivery` | yes |

### P0-3 config and secrets (`test_config.py`, `test_profiles.py`, `test_secrets.py`)

| Item | Test | CI |
|---|---|---|
| Example config loads | `test_config.py::test_the_example_config_loads` | yes |
| Secret fields rejected at any depth | `test_config.py::test_secret_fields_are_rejected_at_any_depth` | yes |
| Each profile guard rejects a bad config | `test_profiles.py::test_live_needs_the_confirm_flag`, `test_live_needs_a_real_broker`, `test_backtest_and_paper_reject_real_brokers_and_trading_credentials`, `test_record_rejects_strategies_and_order_brokers`, `test_each_profile_has_its_own_storage_namespace`, `test_a_storage_root_that_could_overlap_another_profile_is_rejected`, `test_a_run_id_cannot_leave_the_namespace` | yes |
| A fake secret appears in no repr, log or exception | `test_secrets.py::test_values_appear_in_no_repr_log_or_exception`, `test_config.py::test_errors_do_not_echo_input_values` | yes |

### P0-4 clock (`test_clock.py`)

| Item | Test | CI |
|---|---|---|
| Ordering by time, then registration | `test_timers_fire_by_time_then_registration_order` | yes |
| Cancelled timers do not fire, including one cancelled by an earlier callback | `test_cancelled_timers_do_not_fire` | yes |
| Past timers, backwards advance, naive datetimes | `test_a_past_timer_fires_on_the_next_advance_not_inside_call_at`, `test_time_never_goes_backwards`, `test_naive_datetimes_are_rejected` | yes |
| Failing critical timer: alert and callback, both clocks | `test_failing_critical_timer_alerts_and_calls_the_fault_callback`, `test_real_clock_failures_behave_like_sim_clock` | yes |
| Failing non-critical timer is logged, later timers fire | `test_failing_non_critical_timer_is_logged_and_later_timers_fire` | yes |
| RealClock fires and cancels | `test_real_clock_fires_in_time_then_registration_order_and_cancels` | yes |

### P0-5 calendar (`test_calendar.py`, FAKE data)

| Item | Test | CI |
|---|---|---|
| Holidays, weekends, special session, open and close | `test_weekends_and_holidays_have_no_session`, `test_a_special_session_on_a_holiday_replaces_the_hours`, `test_a_special_session_on_a_weekend`, `test_is_open_includes_the_open_and_excludes_the_close` | yes |
| Expiry rules, holiday shift, rule change | `test_each_expiry_rule`, `test_an_expiry_on_a_holiday_moves_back_past_every_closed_day`, `test_a_rule_change_applies_from_its_effective_date` | yes |
| NSE and BSE differ | `test_nse_and_bse_holidays_and_hours_differ`, `test_each_exchange_uses_its_own_holidays` | yes |
| Uncovered dates and FAKE files rejected | `test_an_uncovered_date_raises`, `test_fake_files_are_refused_unless_asked_for`, `test_a_file_marked_fake_is_refused_whatever_its_name`, `test_a_fake_named_file_without_the_mark_is_refused` | yes |

### P0-6 logging (`test_logging.py`)

| Item | Test | CI |
|---|---|---|
| JSON output with all fields | `test_a_record_is_one_json_line_with_all_fields` | yes |
| run_id format | `test_run_id_has_the_format_and_uses_the_given_clock_and_random_source` | yes |
| Sensitive names redacted | `test_sensitive_field_names_are_redacted_at_any_depth` | yes |
| No secret from an exception or traceback | `test_an_exception_is_logged_by_type_and_frames_without_its_text` | yes |
| Configuring twice adds no handlers | `test_configuring_twice_does_not_duplicate_handlers` | yes |

### P0-7 composition root (`test_engine.py`)

| Item | Test | CI |
|---|---|---|
| Every subscription and its `critical` value is listed | `test_every_subscription_of_the_composition_root_states_its_critical_value` | yes |
| Fault callback reaches the notifier without the bus | `test_the_fault_callback_reaches_the_notifier_without_any_bus_dispatch` | yes |
| Timer loop raises; one-off timers for now fire | `test_a_timer_that_keeps_registering_for_now_raises_after_1000_firings`, `test_one_off_timers_for_now_fire_normally_even_after_the_last_tick` | yes |
| Failing reporter stops the engine, run FAILED | `test_a_critical_timer_whose_failure_reporter_raises_stops_the_engine` | yes |
| Critical fault in a backtest: FAILED, no reset | `test_a_critical_fault_in_a_backtest_ends_it_failed_without_reset` | yes |
| Paper, record and live refuse | `test_other_profiles_refuse_to_start_and_build_nothing`, `test_the_command_refuses_and_writes_nothing` | yes |
| Log file for live and record only, redacted | `test_live_and_record_log_to_a_redacted_file_in_the_run_storage_folder`, `test_backtest_and_paper_get_no_log_file` | yes |
| Command exits non-zero after a critical failure | `test_the_command_exits_non_zero_after_a_critical_failure` | yes |
| Runs in CI with no network and no credentials | No test. CI is given no credentials, but nothing blocks its network. | yes |

### Added after P0-7 approval (commit 079b2d2, run in CI as part of e8b4fcf)

| Item | Test | CI |
|---|---|---|
| `kill()` tells the owner once and still logs | `test_engine.py::test_kill_tells_the_owner_once_and_still_logs`, `test_a_kill_switch_event_tells_the_owner_once`, `test_a_kill_after_a_fault_is_also_told` | yes |
| A failing notifier does not stop the kill | `test_engine.py::test_a_failing_notifier_does_not_stop_the_kill` | yes |

### P0-8 secret scanning (`test_secret_scanning.py`)

The five scanner tests are skipped in the three test jobs, which have no gitleaks binary. They run
in the scan job.

| Item | Test | CI |
|---|---|---|
| Separate read-only job, full history, pinned and checked before unpacking | the six workflow tests | yes |
| The current repository passes | the scan step; locally, 22 commits, no leaks | yes |
| A made-up key fails and is not repeated, also when later removed or on another branch | `test_made_up_key_fails_and_is_not_repeated`, `test_key_removed_in_a_later_commit_still_fails`, `test_key_on_a_branch_that_is_not_checked_out_fails` | yes |
| A key added only in a merge resolution fails | `test_key_added_only_in_a_merge_resolution_fails` | no |

## Not done, or carried forward

- P0-8: the scan misses some formats (see the card). Custom rules for Zerodha wait for verified
  formats (P1-6).
- The calendar files cover 2021 to 2027. The owner has checked only 2027, for NSE and NIFTY (see
  `config/calendars/README.md`). M0 does not depend on them.
- Decision 32: the two live-readiness items. Phase 7.
