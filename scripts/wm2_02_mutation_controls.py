"""Run the World Model v2 calendar and authority negative controls on a disposable copy (issue 265).

Each control changes one piece of the shipped code or data in a temporary copy of the files it
needs, runs the test that should notice, and requires that test to fail by assertion. The
change is then undone and the same test must pass. The working tree is never changed.

The engine is the one issue 264 added in ``scripts/wm2_mutation_controls.py``: a control that
cannot be applied exactly once, a test that errors instead of failing, a test that still passes
on the changed copy, or a test that fails without printing the text the control expects is
reported as a failed control. Controls marked with a CrossHair module are detected by a
CrossHair counterexample for the named property.

Usage: python3 -m scripts.wm2_02_mutation_controls [--evidence DIR]
  --evidence DIR  Also save the output of each changed and restored run in DIR, as
                  <control>.changed.log and <control>.restored.log.
"""
from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from scripts.wm2_mutation_controls import Control, run_control

ROOT = Path(__file__).resolve().parents[1]
SUITE = "tests.test_wm2_02_calendar_workforce"
COPIED = (
    "integration/__init__.py", "integration/v2", "evaluations", "generators", "schemas", "fixtures/golden",
    "verification/crosshair", "tests/test_wm2_02_calendar_workforce.py",
)

ACCESS = f"{SUITE}.AccessGrantTests"
SEPARATE = f"{SUITE}.SeparateAuthorityTests"
APPROVAL = f"{SUITE}.ApprovalRuleTests"
CONTROLS = (
    Control("allow-wins-over-deny", "A DENY wins over an ALLOW",
            "integration/v2/authority.py", "    if any_deny is not False:\n        return DENY\n    return ALLOW if any_allow is True else DENY",
            "    return ALLOW if any_allow is True else DENY",
            f"{ACCESS}.test_deny_wins_over_allow_in_any_order", "'ALLOW' != 'DENY'"),
    Control("default-allow", "A request that no grant covers is denied",
            "integration/v2/authority.py", "    return ALLOW if any_allow is True else DENY", "    return ALLOW",
            f"{ACCESS}.test_default_deny", "'ALLOW' != 'DENY'"),
    Control("expired-grant-accepted", "A grant gives nothing from its valid_until on",
            "integration/v2/authority.py", "(valid_until is None or at < valid_until)",
            "(valid_until is None or at <= valid_until)",
            f"{ACCESS}.test_the_validity_interval_is_half_open", "'ALLOW' != 'DENY'"),
    Control("revoked-grant-accepted", "A revoked grant gives nothing after the revocation",
            "integration/v2/authority.py", "    return revoked_from is None or cutoff < revoked_from", "    return True",
            f"{ACCESS}.test_a_revocation_is_not_retroactive", "'ALLOW' != 'DENY'"),
    Control("retroactive-revocation", "A revocation recorded later does not undo earlier access",
            "integration/v2/authority.py", "    return recorded_at if recorded_at >= effective_at else effective_at",
            "    return effective_at",
            f"{ACCESS}.test_a_revocation_is_not_retroactive", "'DENY' != 'ALLOW'"),
    Control("backdated-grant-accepted", "A backdated grant gives nothing before it was recorded",
            "integration/v2/authority.py", "    if recorded_at > cutoff:\n        return False\n", "",
            f"{ACCESS}.test_a_backdated_grant_gives_nothing_before_it_was_recorded", "'ALLOW' != 'DENY'"),
    Control("session-cutoff-ignored", "A request is never answered later than its session's cutoff",
            "integration/v2/authority.py",
            "    return requested_cutoff if requested_cutoff <= session_cutoff else session_cutoff",
            "    return requested_cutoff",
            f"{ACCESS}.test_the_session_binds_the_cutoff", "'ALLOW' != 'DENY'"),
    Control("proposer-approves-own-action", "The approver is another person than the proposer",
            "integration/v2/authority.py", "    if not found and proposer == approver:", "    if False:",
            f"{APPROVAL}.test_maker_checker_truth_table", "self-approval"),
    Control("agent-approves", "The approver is a human",
            "integration/v2/authority.py", "    if approver_is_human is not True:", "    if False:",
            f"{APPROVAL}.test_maker_checker_truth_table", "the approver is an agent"),
    Control("one-authority-replaces-another", "A permit never replaces a missing release",
            "integration/v2/authority.py", "all(held[kind] is True for kind in required)", "any(held[kind] is True for kind in required)",
            f"{SEPARATE}.test_no_kind_of_authority_replaces_a_missing_one", "'ALLOW' != 'DENY'"),
    Control("any-record-releases-a-lot", "Only a Release Authorization clears a lot",
            "integration/v2/authority.py",
            '        if release.get("record_kind") != RELEASE_AUTHORIZATION:\n            continue\n', "",
            f"{SEPARATE}.test_a_release_needs_its_own_record_from_lab_and_quality", "True is not false"),
    Control("draft-permit-clears-work", "Only an issued permit clears work",
            "integration/v2/authority.py", 'permit["status"] != PERMIT_IN_FORCE_STATUS or ', "",
            f"{SEPARATE}.test_a_permit_counts_only_when_issued_for_this_work_and_time", "True is not false : DRAFT"),
    Control("write-back-at-level-two", "Control levels 0 to 2 take no write-back",
            "integration/v2/authority.py", "    if control_level <= 2 or autonomous is not False:",
            "    if control_level <= 1 or autonomous is not False:",
            f"{APPROVAL}.test_no_write_back_reaches_control_levels_0_to_2", "'ALLOW' != 'DENY'"),
    Control("recycled-login-resolves-in-the-gap", "A login between its two holders names nobody",
            "integration/v2/authority.py", "        if record_in_force(identity, at):\n            found.add",
            '        if utc_z_to_micros(identity["valid_from_utc"]) <= at:\n            found.add',
            f"{SUITE}.IdentityAndHistoryTests.test_a_handle_resolves_only_when_exactly_one_mapping_is_in_force",
            "a recycled login names somebody between its two holders"),
    Control("comma-joined-roles-accepted", "A visibility list names one role per entry",
            "integration/v2/authority.py", '        if not isinstance(name, str) or "," in name:',
            "        if not isinstance(name, str):",
            f"{SUITE}.IdentityAndHistoryTests.test_visibility_is_one_row_per_role_and_never_comma_joined",
            "a comma-joined entry passes when the catalog lists it"),
    Control("reading-counts-as-reliance", "A read receipt is not reliance on the evidence",
            "integration/v2/authority.py", 'if record["record_type"] == "relied_on_evidence"',
            'if record["record_type"] in ("relied_on_evidence", "read_receipt")',
            f"{SUITE}.IdentityAndHistoryTests.test_a_sound_decision_history_has_no_problem_and_reading_is_not_reliance",
            "EV-9.r1"),
    Control("naive-local-hourly-rollup", "The repeated hour of a 25-hour day stays two buckets",
            "integration/v2/world_calendar.py", "            totals[hour_bucket_micros(start, at)] += amount\n",
            "            totals[start + int(project_chicago(ts_utc).local[11:13]) * HOUR_MICROS] += amount\n",
            f"{SUITE}.CalendarTests.test_an_hourly_rollup_keeps_the_repeated_hour_as_two_buckets",
            "AssertionError: 1110 != 10"),
    Control("night-shift-always-twelve-hours", "The night shift is 13 or 11 hours when the clock changes",
            "integration/v2/world_calendar.py",
            "            chicago_wall_hour_to_micros(start_day + timedelta(days=1), DAY_SHIFT_START_HOUR),\n",
            "            chicago_wall_hour_to_micros(start_day, NIGHT_SHIFT_START_HOUR) + 12 * HOUR_MICROS,\n",
            f"{SUITE}.CalendarTests.test_the_six_clock_changes_match_the_hand_built_table",
            "'2025-11-02T11:00:00.000000Z') != "),
    Control("business-day-fixed-utc-offset", "A business day starts at Chicago midnight in winter too",
            "integration/v2/world_calendar.py",
            "    return chicago_wall_hour_to_micros(day, 0), chicago_wall_hour_to_micros(day + timedelta(days=1), 0)",
            "    return chicago_wall_hour_to_micros(day, 0), chicago_wall_hour_to_micros(day, 0) + 24 * HOUR_MICROS",
            f"{SUITE}.CalendarTests.test_the_world_has_1096_business_days_that_join_without_a_gap",
            "'2025-11-03T06:00:00.000000Z' != '2025-11-03T05:00:00.000000Z'"),
    Control("spur-outside-the-tank-ledger", "Both ULSD lines draw on the one TK-301 ledger",
            "integration/v2/design_basis.py", "for line_id in sorted(allowed)))", "for line_id in sorted(allowed)[:1]))",
            f"{SUITE}.DesignBasisTests.test_both_lines_draw_on_one_tank_ledger", "40000.0 != 52000.0"),
    Control("spur-undersized-pump", "The spur pumps can move the contracted volume",
            "fixtures/golden/refinery_a_design_basis_v2_additions.yaml",
            'role: "primary", h0_m: 75.0', 'role: "primary", h0_m: 30.0',
            f"{SUITE}.DesignBasisTests.test_the_spur_passes_the_existing_hydraulics_equation_with_either_pump",
            "('LINE-ULSD-DISP-T3', 'P-303A')"),
    Control("owner-pending-governance-overwritable", "Real-repository governance stays OWNER_PENDING",
            "schemas/v2/workforce_v2.schema.json",
            '"real_repository_identity_steward": {\n          "const": "OWNER_PENDING"\n        }',
            '"real_repository_identity_steward": {\n          "type": "string"\n        }',
            f"{SUITE}.WorkforceSliceTests.test_governance_stays_owner_pending_and_the_steward_is_labelled_synthetic",
            "[] == []"),
    Control("authority-records-interchangeable", "An Access Grant is not a valid Release Authorization",
            "schemas/v2/release_authorization.schema.json",
            '"record_kind": {\n      "const": "RELEASE_AUTHORIZATION"\n    }', '"record_kind": {\n      "type": "string"\n    }',
            f"{SEPARATE}.test_the_three_record_schemas_are_closed_and_do_not_overlap", "[] == []"),
    Control("contractor-deny-removed", "A contractor's unauthorized attempt on finance data is denied",
            "fixtures/golden/workforce_v2.json", '   "effect": "DENY",', '   "effect": "ALLOW",',
            f"{SUITE}.MessinessTests.test_case_4_every_unauthorized_attempt_is_denied", "('ALLOW', 'DENY') != ('DENY', 'DENY')"),
    Control("slice-drifts-from-its-generator", "The committed slice is what the generator writes",
            "generators/workforce_v2.py", 'SEED = "ppc-workforce-v2/1"', 'SEED = "ppc-workforce-v2/2"',
            f"{SUITE}.WorkforceSliceTests.test_the_committed_slice_is_what_the_generator_writes",
            "the committed slice is not the generator's output"),
    Control("vacant-seat-filled-by-an-outsider", "A manager outside the lab never issues a release",
            "integration/v2/workforce.py", 'for row in slice_data["positions"] if row["role_name"] in same_authority\n',
            'for row in slice_data["positions"]\n',
            f"{SUITE}.MessinessTests.test_case_6_a_manager_outside_the_lab_never_issues_a_release_during_the_vacancy",
            "a manager outside Lab and Quality is on the release route"),
    Control("self-issued-release-clears-a-lot", "A release that its own requester issued clears nothing",
            "integration/v2/authority.py", '        if release.get("issuer_role") not in issuer_roles or not issued_by_another(release):',
            '        if release.get("issuer_role") not in issuer_roles:',
            f"{SEPARATE}.test_the_issuer_of_a_release_or_permit_is_not_the_person_who_asked", "issued clears the lot"),
    Control("self-issued-permit-covers-work", "A permit that its own requester issued covers nothing",
            "integration/v2/authority.py", "        if not issued_by_another(permit):\n            continue\n", "",
            f"{SEPARATE}.test_the_issuer_of_a_release_or_permit_is_not_the_person_who_asked", "issued covers the work"),
    Control("release-clears-another-disposition", "A release clears only the disposition it names",
            "integration/v2/authority.py", '        if release.get("lot_id") != lot_id or release.get("disposition") != disposition:',
            '        if release.get("lot_id") != lot_id:',
            f"{SEPARATE}.test_a_release_clears_only_the_disposition_it_names", "a release for BLENDING clears COMMERCIAL_AVAILABILITY"),
    Control("permit-covers-another-work-order", "A permit covers only the work order it names",
            "integration/v2/authority.py", '        if permit["area"] != area or permit["work_order_id"] != work_order_id:',
            '        if permit["area"] != area:',
            f"{SEPARATE}.test_a_permit_counts_only_when_issued_for_this_work_and_time",
            "a permit for one work order covers another"),
    Control("text-passes-as-human-approval", "Only the boolean True says a human approved a write",
            "integration/v2/authority.py", "    return ALLOW if human_approved is True else DENY", "    return ALLOW if human_approved else DENY",
            f"{APPROVAL}.test_no_write_back_reaches_control_levels_0_to_2",
            "passes with autonomous=False and human_approved='true'"),
    Control("deny-evaded-by-another-spelling", "A DENY for a person binds every spelling of the identifier",
            "integration/v2/authority.py", "        named = wanted is not None and wanted == person_key(person_id)",
            '        named = principal["id"] == person_id',
            f"{ACCESS}.test_a_person_is_one_person_in_any_spelling_and_a_text_is_not_a_list_of_roles",
            "a DENY for PER-101 does not bind 'per-101'"),
    Control("blank-requester-gets-a-role-grant", "A requester whose identity did not resolve is denied",
            "integration/v2/authority.py", "    if person_key(person_id) is None or not _name_list(role_names):",
            "    if not person_id or not _name_list(role_names):",
            f"{ACCESS}.test_a_person_is_one_person_in_any_spelling_and_a_text_is_not_a_list_of_roles",
            "a role grant opens access to the unresolved requester ' '"),
    Control("re-read-hides-the-first-read", "A later re-read does not hide the first read",
            "integration/v2/authority.py", "        first_read[key] = min(at(record), first_read.get(key, at(record)))",
            "        first_read[key] = at(record)",
            f"{SUITE}.IdentityAndHistoryTests.test_a_later_re_read_does_not_hide_the_first_read",
            "a re-read after the reliance hides the first read"),
    Control("approval-without-reliance", "An approval needs evidence its decider relied on",
            "integration/v2/authority.py", '        if decision["outcome"] == "APPROVED" and not any(', "        if False and not any(",
            f"{SUITE}.IdentityAndHistoryTests.test_a_sound_decision_history_has_no_problem_and_reading_is_not_reliance",
            "approved without evidence the decider relied on"),
    Control("override-of-any-record", "An override names a dissent of the same decision",
            "integration/v2/authority.py", '    dissents = {record["record_id"]: at(record) for record in by_type.get("dissent", [])}',
            '    dissents = {record["record_id"]: at(record) for record in records}',
            f"{SUITE}.IdentityAndHistoryTests.test_dissent_and_override_are_records_of_their_own",
            "an override of R22-8 passes"),
    Control("delegate-who-left-decides", "A delegate decides only while holding an assignment",
            "integration/v2/workforce.py", '        and roles_at(slice_data, delegation["delegate_person_id"], at_utc)\n', "",
            f"{SUITE}.MessinessTests.test_a_delegate_who_holds_no_assignment_any_more_does_not_decide",
            "a delegate who left still decides"),
    Control("delegation-of-another-role-s-policy", "A delegation gives only the policies of its delegator's role",
            "integration/v2/workforce.py", "                if policy_roles[policy_id] != held_role:", "                if False:",
            f"{SUITE}.WorkforceSliceTests.test_a_slice_with_a_broken_reference_or_interval_is_refused",
            "AP-02 is not a policy of the delegator's role"),
    Control("wrong-role-approval-allowed", "A person outside the policy's roles never approves",
            "integration/v2/workforce.py",
            "    return authority.ALLOW if on_route else authority.DENY",
            "    return authority.ALLOW",
            f"{SUITE}.MessinessTests.test_case_4_wrong_role_approvals_and_self_approvals_are_denied_for_their_own_reason",
            "a person outside the policy's roles approves"),
    Control("non-human-on-the-route-approves", "An approver on the route is still a human",
            "integration/v2/workforce.py",
            "    if authority.maker_checker_problems(proposer_person_id, approver_person_id, approver_is_human):\n"
            "        return authority.DENY\n", "",
            f"{SUITE}.MessinessTests.test_case_4_wrong_role_approvals_and_self_approvals_are_denied_for_their_own_reason",
            "an approver on the route that is no human approves"),
    Control("attempt-kinds-drift", "Case 4 holds two attempts of each of the three kinds",
            "fixtures/golden/workforce_v2.json",
            '"kind": "WRONG_ROLE_APPROVAL",\n    "authority": "APPROVE_ACTION"', '"kind": "SELF_APPROVAL",\n    "authority": "APPROVE_ACTION"',
            f"{SUITE}.MessinessTests.test_the_counts_are_the_calibrated_ones", "wrong_role_approval_attempts"),
    Control("login-two-people-claim-is-listed", "A login two people claim is listed for neither",
            "integration/v2/workforce_projections.py", "        if len(people) == 1:", "        if people:",
            f"{SUITE}.ProjectionTests.test_the_native_view_leaves_out_a_login_that_two_people_claim_at_once",
            "a login two people claim is listed for one of them"),
    Control("one-identifier-two-names", "A view never gives one identifier two names",
            "integration/v2/workforce_projections.py", 'and person in names and value["display_name"] != names[person]:', "and False:",
            f"{SUITE}.ProjectionTests.test_a_view_that_gives_one_identifier_two_names_or_one_login_two_people_is_reported",
            "is not the name of"),
    Control("day-without-bounds-returned", "Every business day the calendar names has bounds",
            "integration/v2/world_calendar.py", "    _require_business_day(day)\n    return day\n", "    return day\n",
            f"{SUITE}.CalendarTests.test_every_day_and_shift_the_calendar_names_has_bounds_at_the_edges_of_the_chicago_rule",
            "gets a business day without bounds"),
    Control("crosshair-allow-wins-over-deny", "CrossHair finds the request where an ALLOW beats a DENY",
            "integration/v2/authority.py", "    if any_deny is not False:\n        return DENY\n    return ALLOW if any_allow is True else DENY",
            "    return ALLOW if any_allow is True else DENY",
            "prop_deny_wins_and_default_is_deny", "prop_deny_wins_and_default_is_deny(", "check_wm2_authority"),
    Control("crosshair-expired-grant-accepted", "CrossHair finds the cutoff equal to valid_until",
            "integration/v2/authority.py", "(valid_until is None or at < valid_until)",
            "(valid_until is None or at <= valid_until)",
            "prop_expiry_boundary", "prop_expiry_boundary(", "check_wm2_authority"),
    Control("crosshair-retroactive-revocation", "CrossHair finds the cutoff between the effective time and the recording",
            "integration/v2/authority.py", "    return recorded_at if recorded_at >= effective_at else effective_at",
            "    return effective_at",
            "prop_revocation_is_never_retroactive", "prop_revocation_is_never_retroactive(", "check_wm2_authority"),
    Control("crosshair-proposer-approves-own-action", "CrossHair finds the approver who is the proposer",
            "integration/v2/authority.py", "    if not found and proposer == approver:", "    if False:",
            "prop_maker_checker_boundary", "prop_maker_checker_boundary(", "check_wm2_authority"),
    Control("crosshair-write-back-at-level-two", "CrossHair finds the write-back at level 2",
            "integration/v2/authority.py", "    if control_level <= 2 or autonomous is not False:",
            "    if control_level <= 1 or autonomous is not False:",
            "prop_no_write_below_level_three_boundary", "prop_no_write_below_level_three_boundary(", "check_wm2_authority"),
    Control("crosshair-wall-clock-hour-bucket", "CrossHair finds the instant whose bucket does not hold it",
            "integration/v2/world_calendar.py",
            "    return day_start + ((at - day_start) // HOUR_MICROS) * HOUR_MICROS",
            "    return day_start + ((at - day_start) // HOUR_MICROS % 24) * HOUR_MICROS",
            "prop_hour_bucket_holds_its_instant", "prop_hour_bucket_holds_its_instant(", "check_wm2_calendar"),
    # One control for each guard the second independent review of issue 265 asked for.
    Control('role-deny-evaded-by-another-spelling', 'A role DENY binds every spelling of the person',
            'integration/v2/workforce.py', '        if authority.person_key(row["person_id"]) == wanted\n',
            '        if row["person_id"] == person_id\n',
            f"{SUITE}.AccessGrantTests.test_a_role_deny_binds_every_spelling_of_the_person",
            'a role DENY does not bind'),
    Control('wildcard-matches-a-blank-request', 'A request that names no action, resource or channel matches no grant',
            'integration/v2/authority.py', '    return _named(value) and (pattern == ANY or pattern == value)',
            '    return pattern == ANY or pattern == value',
            f"{SUITE}.AccessGrantTests.test_a_request_that_names_no_action_resource_or_channel_matches_no_grant",
            'a wildcard grant allows a request whose'),
    Control('record-without-an-end-is-open-ended', 'A record that leaves out valid_until_utc is not in force',
            'integration/v2/authority.py', '    if any(field not in record for field in _CLOCK_FIELDS):\n        return False\n',
            '',
            f"{SUITE}.AccessGrantTests.test_a_record_that_leaves_out_a_clock_or_its_revocation_is_not_in_force",
            'a record without valid_until_utc is in force'),
    Control('record-without-a-revocation-is-unrevoked', 'A revocable record that leaves out its revocation field is not in force',
            'integration/v2/authority.py', '    if revocable and "revocation" not in record:\n        return False\n',
            '',
            f"{SUITE}.AccessGrantTests.test_a_record_that_leaves_out_a_clock_or_its_revocation_is_not_in_force",
            'a record without revocation is in force'),
    Control('text-passes-as-nothing-denies', 'Only the boolean False says that nothing denies',
            'integration/v2/authority.py', '    if any_deny is not False:',
            '    if any_deny:',
            f"{SUITE}.AccessGrantTests.test_only_the_two_booleans_combine_into_allow",
            "passes as 'nothing denies'"),
    Control('text-passes-as-something-allows', 'Only the boolean True says that something allows',
            'integration/v2/authority.py', '    return ALLOW if any_allow is True else DENY',
            '    return ALLOW if any_allow else DENY',
            f"{SUITE}.AccessGrantTests.test_only_the_two_booleans_combine_into_allow",
            "passes as 'something allows'"),
    Control('text-passes-as-issuer-roles', 'One text is not a list of release issuer roles',
            'integration/v2/authority.py', '    if not (_named(lot_id) and _named(disposition) and _name_list(issuer_roles)):',
            '    if not (_named(lot_id) and _named(disposition)):',
            f"{SUITE}.SeparateAuthorityTests.test_one_text_is_not_a_list_of_issuer_roles_and_a_blank_request_is_covered_by_nothing",
            'passes as a list of issuer roles'),
    Control('release-without-a-disposition-clears-a-blank-request', 'A release that names no disposition clears nothing',
            'integration/v2/authority.py', '    if not (_named(lot_id) and _named(disposition) and _name_list(issuer_roles)):',
            '    if not (_named(lot_id) and _name_list(issuer_roles)):',
            f"{SUITE}.SeparateAuthorityTests.test_one_text_is_not_a_list_of_issuer_roles_and_a_blank_request_is_covered_by_nothing",
            'a release without a disposition clears'),
    Control('text-passes-as-permit-issuer-roles', 'One text is not a list of permit issuer roles',
            'integration/v2/authority.py', '_named(area) and _name_list(issuer_roles)):',
            '_named(area)):',
            f"{SUITE}.SeparateAuthorityTests.test_one_text_is_not_a_list_of_issuer_roles_and_a_blank_request_is_covered_by_nothing",
            'passes as a list of permit issuer roles'),
    Control('text-passes-as-an-authority', 'Only the boolean True says a kind of authority is present',
            'integration/v2/authority.py', 'all(held[kind] is True for kind in required)',
            'all(held[kind] for kind in required)',
            f"{SUITE}.SeparateAuthorityTests.test_only_the_boolean_true_says_a_kind_of_authority_is_present",
            'passes as an authority that is present'),
    Control('text-stops-the-approval-clock', 'Only the boolean True says a request was decided',
            'integration/v2/authority.py', '    if decided is True:',
            '    if decided:',
            f"{SUITE}.ApprovalRuleTests.test_only_the_boolean_true_says_decided_or_that_the_delegator_holds_the_seat",
            'stops the clock of a request'),
    Control('text-passes-as-the-delegator-holding-the-seat', 'Only the boolean True says the delegator holds the assignment',
            'integration/v2/authority.py', '    return delegator_holds_assignment is True and record_in_force(delegation, at)',
            '    return delegator_holds_assignment and record_in_force(delegation, at)',
            f"{SUITE}.ApprovalRuleTests.test_only_the_boolean_true_says_decided_or_that_the_delegator_holds_the_seat",
            "passes as 'the delegator holds the seat'"),
    Control('text-passes-as-a-list-of-policies', 'One text is not a list of delegated policies',
            'integration/v2/authority.py', '            and _name_list(delegation["policy_ids"])\n',
            '',
            f"{SUITE}.ApprovalRuleTests.test_only_the_boolean_true_says_decided_or_that_the_delegator_holds_the_seat",
            'a text passes as a list of policies'),
    Control('late-reliance-counts-as-relied-on', 'Reliance recorded after the decision is not what the decision relied on',
            'integration/v2/authority.py', '        and (decided_at is None or utc_z_to_micros(record["recorded_at_utc"]) <= decided_at)\n',
            '',
            f"{SUITE}.IdentityAndHistoryTests.test_reliance_recorded_after_the_decision_is_reported_and_is_not_what_the_decision_relied_on",
            'evidence recorded after the decision counts as what the decision relied on'),
    Control('late-reliance-not-reported', 'Reliance recorded after the decision is reported',
            'integration/v2/authority.py', '            if at(record) > decided_at:\n                found.append(f"{record[\'record_id\']}: reliance recorded',
            '            if False:\n                found.append(f"{record[\'record_id\']}: reliance recorded',
            f"{SUITE}.IdentityAndHistoryTests.test_reliance_recorded_after_the_decision_is_reported_and_is_not_what_the_decision_relied_on",
            'R22-91: reliance recorded after the authorization_decision'),
    Control('another-spelling-is-another-person-in-a-history', 'The people of a decision history are compared as people',
            'integration/v2/authority.py', '        return person_key(record["person_id"])\n',
            '        return record["person_id"]\n',
            f"{SUITE}.IdentityAndHistoryTests.test_the_people_of_a_decision_history_are_compared_as_people",
            'another spelling of a person is taken for another person'),
    Control('text-passes-as-a-role-catalog', 'One text is not a role catalog',
            'integration/v2/authority.py', '    if not _name_list(role_catalog):\n        return ["role_catalog: expected a collection with one role name per entry"]\n',
            '',
            f"{SUITE}.IdentityAndHistoryTests.test_one_text_is_not_a_role_catalog",
            'passes as a role catalog'),
    Control('approver-in-another-spelling-is-another-person', 'An approver on the route is one person in any spelling',
            'integration/v2/workforce.py', '    on_route = any(authority.person_key(step["person_id"]) == approver for step in route)',
            '    on_route = any(step["person_id"] == approver_person_id for step in route)',
            f"{SUITE}.MessinessTests.test_an_approver_on_the_route_is_one_person_in_any_spelling",
            'is not taken for'),
    Control('unknown-seat-taken-for-the-top-seat', 'A seat the slice does not have is not the top seat',
            'integration/v2/workforce.py', '    if position_id not in {row["position_id"] for row in slice_data["positions"]}:\n        raise ValueError(f"{position_id}: not a position of the slice")\n',
            '',
            f"{SUITE}.MessinessTests.test_an_unknown_seat_is_not_taken_for_the_top_seat",
            'is taken for the top seat'),
    Control('object-in-a-name-field-accepted', 'A name field holds a text that names a person or role of the slice',
            'integration/v2/workforce_projections.py', '            if not isinstance(item, str) or item not in known:',
            '            if isinstance(item, str) and item not in known:',
            f"{SUITE}.ProjectionTests.test_a_view_with_the_wrong_shape_in_a_name_field_is_reported",
            "'person_id': {}"),
    Control('mapping-in-the-place-of-a-name-list-accepted', 'A field for several names holds a list',
            'integration/v2/workforce_projections.py', '        if key in fields[1] and not isinstance(value, list):\n            found.append(f"{key}: {value} is not a list of names")\n            return\n',
            '',
            f"{SUITE}.ProjectionTests.test_a_view_with_the_wrong_shape_in_a_name_field_is_reported",
            "{'roles': [{'person_ids': {'PER-101': True}}]} is accepted"),
    Control('review-lane-role-not-checked', 'The review lane role of a view is a role of the slice',
            'integration/v2/workforce_projections.py', '("canonical_role", "role_name", "review_lane_role")',
            '("canonical_role", "role_name")',
            f"{SUITE}.ProjectionTests.test_a_view_with_the_wrong_shape_in_a_name_field_is_reported",
            "{'lanes': [{'review_lane_role': 'Not A Role'}]} is accepted"),
)


def make_copy(target: Path, root: Path = ROOT) -> None:
    for name in COPIED:
        source, destination = root / name, target / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        if source.is_dir():
            shutil.copytree(source, destination, ignore=shutil.ignore_patterns("__pycache__"))
        else:
            shutil.copy2(source, destination)
    subprocess.run(["git", "init", "--quiet", str(target)], check=True, capture_output=True)


def run_all(controls=CONTROLS, root: Path = ROOT, evidence: Path | None = None) -> dict[str, str]:
    results = {}
    with tempfile.TemporaryDirectory(prefix="ppc-wm2-02-controls-") as tmp:
        copy = Path(tmp)
        make_copy(copy, root)
        for control in controls:
            results[control.name] = run_control(control, copy, evidence)
    return results


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    evidence = None
    if args[:1] == ["--evidence"] and len(args) == 2:
        evidence = Path(args[1])
        evidence.mkdir(parents=True, exist_ok=True)
    elif args:
        print(__doc__, file=sys.stderr)
        return 2
    results = run_all(evidence=evidence)
    for control in CONTROLS:
        problem = results[control.name]
        print(f"  {'FAIL' if problem else 'ok  '}  {control.name} · {control.claim}" + (f" · {problem}" if problem else ""))
    failed = sum(bool(problem) for problem in results.values())
    print(f"{len(results) - failed} of {len(results)} negative controls failed before the change was undone "
          "and passed after it.")
    return int(bool(failed))


if __name__ == "__main__":
    sys.exit(main())
