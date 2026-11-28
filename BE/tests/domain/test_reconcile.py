from datetime import UTC, datetime

from app.domain.enums import Priority, Scope, TaskKind, TaskStatus, TicketStatus
from app.domain.events import Analysis, EventKind, NormalizedEvent, PriorityOverride
from app.domain.reconcile import (
    CreateCase,
    Flag,
    LinkCase,
    ProposeClose,
    Reopen,
    SetFacts,
    SetPriority,
    UpdateCase,
    UpdateTask,
    reconcile,
)
from tests.domain.conftest import NOW, make_case, set_status, task_of

RSV, UNIT = "rsv-3eeb36b503f1", "unt-a80ad179fd0b"


def guest(text="no heating", **kw) -> NormalizedEvent:
    return NormalizedEvent(
        at=NOW, kind=EventKind.guest_message, source="guest", text=text,
        reservation_id=RSV, unit_id=UNIT, **kw,
    )  # fmt: skip


def partner(text, kind=EventKind.technician_note, **kw) -> NormalizedEvent:
    return NormalizedEvent(
        at=NOW, kind=kind, source="Haustechnik Kowalczyk", text=text,
        reservation_id=RSV, unit_id=UNIT, **kw,
    )  # fmt: skip


def ops[T](commands: list, cls: type[T]) -> list[T]:
    return [c for c in commands if isinstance(c, cls)]


def only_create(commands: list) -> CreateCase:
    (create,) = commands
    assert isinstance(create, CreateCase)
    return create


# Rule 1: unknown case type is treated as none
def test_unknown_case_type_falls_back_to_guest_comms_defaults(playbook):
    a = Analysis(category="new_issue", case_type_id="made_up", summary="something odd")
    create = only_create(reconcile(guest(), a, [], playbook, NOW))
    assert isinstance(create, CreateCase)
    assert create.case_type_id is None
    assert (create.team, create.priority) == ("guest_comms", Priority.medium)
    assert [t.kind for t in create.tasks] == [TaskKind.guest_contact]


# Rule 2 and 8: same problem updates, never duplicates; a different problem is a different case
def test_same_case_type_twice_gives_one_case(playbook):
    existing = make_case(playbook)
    a = Analysis(category="new_issue", case_type_id="no_heating_hot_water", summary="still cold")
    commands = reconcile(guest("still no hot water"), a, [existing], playbook, NOW)
    assert not ops(commands, CreateCase)
    (update,) = ops(commands, UpdateCase)
    assert update.ticket_id == existing.id


def test_different_case_type_creates_a_second_case(playbook):
    existing = make_case(playbook)
    a = Analysis(category="new_issue", case_type_id="lockout_access", summary="key box stuck")
    commands = reconcile(guest("key box is stuck"), a, [existing], playbook, NOW)
    (create,) = ops(commands, CreateCase)
    assert create.case_type_id == "lockout_access"
    assert create.priority is Priority.urgent


# Rule 3: unknown ticket number becomes a create
def test_unknown_ticket_number_becomes_a_create(playbook):
    a = Analysis(category="new_issue", case_type_id="wifi_internet", ticket_number=999)
    assert ops(reconcile(guest("no internet"), a, [], playbook, NOW), CreateCase)


# Rule 4: priority comes from the playbook; an override needs a stated reason
def test_priority_comes_from_the_playbook(playbook):
    a = Analysis(category="new_issue", case_type_id="no_heating_hot_water")
    create = only_create(reconcile(guest(), a, [], playbook, NOW))
    assert (create.priority, create.priority_reason) == (Priority.high, None)


def test_override_with_reason_is_applied_and_recorded(playbook):
    override = PriorityOverride(priority=Priority.urgent, reason="Child with a cold, 15 degrees")
    a = Analysis(
        category="new_issue", case_type_id="no_heating_hot_water", priority_override=override
    )
    create = only_create(reconcile(guest(), a, [], playbook, NOW))
    assert create.priority is Priority.urgent
    assert create.priority_reason == "Child with a cold, 15 degrees"


def test_override_without_reason_is_ignored(playbook):
    override = PriorityOverride(priority=Priority.urgent, reason="  ")
    a = Analysis(
        category="new_issue", case_type_id="no_heating_hot_water", priority_override=override
    )
    create = only_create(reconcile(guest(), a, [], playbook, NOW))
    assert create.priority is Priority.high


def test_override_on_an_existing_case_sets_priority_with_reason(playbook):
    existing = make_case(playbook)
    override = PriorityOverride(priority=Priority.urgent, reason="Son has a runny nose")
    a = Analysis(
        category="new_issue", case_type_id="no_heating_hot_water", priority_override=override
    )
    commands = reconcile(guest(), a, [existing], playbook, NOW)
    (change,) = ops(commands, SetPriority)
    assert (change.priority, change.reason) == (Priority.urgent, "Son has a runny nose")


# Rule 5: closing: low and agent may resolve -> resolve; otherwise a person confirms
def test_low_priority_case_the_agent_may_resolve_closes_alone(playbook):
    case = make_case(playbook, "house_info")
    a = Analysis(category="resolution_signal", ticket_number=case.number, summary="Got the wifi")
    commands = reconcile(guest("thanks, works"), a, [case], playbook, NOW)
    (close,) = ops(commands, ProposeClose)
    assert close.outcome == "resolve"


def test_higher_priority_only_proposes_the_close(playbook):
    case = make_case(playbook)
    a = Analysis(category="resolution_signal", ticket_number=case.number, summary="Warm again")
    (close,) = ops(reconcile(guest("it is warm"), a, [case], playbook, NOW), ProposeClose)
    assert close.outcome == "propose"


def test_an_active_hold_never_resolves_alone(playbook):
    case = make_case(playbook, "house_info", active_holds=1)
    a = Analysis(category="resolution_signal", ticket_number=case.number)
    (close,) = ops(reconcile(guest("ok"), a, [case], playbook, NOW), ProposeClose)
    assert close.outcome == "propose"


# Rule 6: every case gets a ticket, also when the agent answers alone
def test_a_question_the_agent_answers_still_creates_a_resolved_ticket(playbook):
    a = Analysis(category="question", case_type_id="house_info", summary="Sent the wifi password")
    create = only_create(reconcile(guest("what is the wifi password?"), a, [], playbook, NOW))
    assert create.status is TicketStatus.resolved_by_agent
    assert create.resolution_note == "Sent the wifi password"
    assert create.fix_confirmed and create.guest_informed


def test_a_question_the_agent_may_not_resolve_opens_a_normal_case(playbook):
    a = Analysis(category="question", case_type_id="stay_extension", summary="One more week?")
    create = only_create(reconcile(guest("can I stay a week longer?"), a, [], playbook, NOW))
    assert create.status is TicketStatus.open


# Rule 7: noise and status updates never create
def test_noise_and_status_updates_never_create_a_case(playbook):
    for category in ("noise", "status_update"):
        a = Analysis(category=category, summary="thanks")
        assert reconcile(guest("thanks"), a, [], playbook, NOW) == []
    existing = make_case(playbook)
    a = Analysis(category="status_update", case_type_id="no_heating_hot_water", summary="any news?")
    commands = reconcile(guest("any news?"), a, [existing], playbook, NOW)
    assert [type(c) for c in commands] == [UpdateCase]


# Rule 9: the problem is reported again after the fix was done
def test_problem_reported_again_reopens_the_done_fix_task(playbook):
    case = make_case(playbook)
    fix = task_of(case, TaskKind.fix)
    set_status(fix, TaskStatus.done)
    a = Analysis(category="new_issue", case_type_id="no_heating_hot_water", problem_persists=True)
    commands = reconcile(guest("still no heating!"), a, [case], playbook, NOW)
    (reopen,) = ops(commands, Reopen)
    assert reopen.task_id == fix.id
    (flag,) = ops(commands, Flag)
    assert flag.code == "job_done_but_problem_persists"


# Rule 10: partner notes update the task of the sender; owners only touch Property Management
def test_technician_note_updates_the_technicians_task(playbook):
    case = make_case(playbook)
    fix = task_of(case, TaskKind.fix)
    fix.assignee_ref = "tech-kowalczyk"
    due = datetime(2026, 11, 30, 8, 0, tzinfo=UTC)
    a = Analysis(
        category="status_update",
        summary="Ignition electrode broken, part arrives Monday",
        task_status=TaskStatus.waiting,
        waiting_on="Spare part",
        due_at=due,
    )
    e = partner("Zündelektrode defekt, Teil kommt Montag", actor_ref="tech-kowalczyk")
    commands = reconcile(e, a, [case], playbook, NOW)
    (update,) = ops(commands, UpdateTask)
    assert update.task_id == fix.id
    assert (update.status, update.waiting_on, update.due_at) == (
        TaskStatus.waiting,
        "Spare part",
        due,
    )
    assert not ops(commands, CreateCase)


def test_owner_email_only_touches_the_property_management_task(playbook):
    case = make_case(playbook)
    pm = next(t for t in case.tasks if t.team == "property_management")
    a = Analysis(category="status_update", summary="Owner wants to call about the boiler offer")
    e = partner("Frau Weiß: Telefonat zuerst", kind=EventKind.owner_email, actor_team="maintenance")
    (update,) = ops(reconcile(e, a, [case], playbook, NOW), UpdateTask)
    assert update.task_id == pm.id


def test_unknown_sender_without_a_matching_task_is_flagged_not_guessed(playbook):
    case = make_case(playbook)
    a = Analysis(category="status_update", summary="hello")
    e = partner("hello", actor_team="finops")
    commands = reconcile(e, a, [case], playbook, NOW)
    assert [c.code for c in ops(commands, Flag)] == ["no_task_for_sender"]
    assert not ops(commands, UpdateTask)


def test_partner_event_without_any_case_is_flagged_and_never_creates(playbook):
    a = Analysis(category="new_issue", case_type_id="no_heating_hot_water", summary="x")
    commands = reconcile(partner("something"), a, [], playbook, NOW)
    assert [c.code for c in ops(commands, Flag)] == ["unmatched_event"]
    assert not ops(commands, CreateCase)


def test_technician_fixed_confirms_the_fix_and_asks_to_tell_the_guest(playbook):
    case = make_case(playbook)
    fix = task_of(case, TaskKind.fix)
    fix.assignee_ref = "tech"
    a = Analysis(
        category="resolution_signal", summary="Boiler repaired", task_status=TaskStatus.done
    )
    commands = reconcile(partner("fertig", actor_ref="tech"), a, [case], playbook, NOW)
    (facts,) = ops(commands, SetFacts)
    assert facts.fix_confirmed is True and facts.guest_informed is None
    # Rule 12: the guest has not been told, so no close yet; the guest task is prompted instead.
    assert not ops(commands, ProposeClose)
    assert [c.code for c in ops(commands, Flag)] == ["close_blocked"]
    contact = task_of(case, TaskKind.guest_contact)
    assert any(
        c.task_id == contact.id and c.status is TaskStatus.in_progress
        for c in ops(commands, UpdateTask)
    )


def test_telling_the_guest_after_the_fix_proposes_the_close(playbook):
    case = make_case(playbook, fix_confirmed_at=NOW)
    e = NormalizedEvent(
        at=NOW, kind=EventKind.outbound_message, source="agent", text="Heating is back",
        reservation_id=RSV, unit_id=UNIT,
    )  # fmt: skip
    a = Analysis(category="status_update", ticket_number=case.number, summary="Told the guest")
    commands = reconcile(e, a, [case], playbook, NOW)
    assert ops(commands, SetFacts)[0].guest_informed is True
    assert ops(commands, ProposeClose)[0].outcome == "propose"


# Rule 12: a close needs both facts
def test_guest_saying_fixed_confirms_both_facts(playbook):
    case = make_case(playbook)
    a = Analysis(category="resolution_signal", ticket_number=case.number, summary="Warm again")
    commands = reconcile(guest("it is warm again"), a, [case], playbook, NOW)
    facts = ops(commands, SetFacts)[0]
    assert facts.fix_confirmed and facts.guest_informed
    assert ops(commands, ProposeClose)


def test_resolution_signal_with_no_single_matching_case_is_flagged(playbook):
    a = Analysis(category="resolution_signal", summary="ok fixed")
    two = [make_case(playbook, number=1), make_case(playbook, "lockout_access", number=2)]
    commands = reconcile(guest("fixed"), a, two, playbook, NOW)
    assert [c.code for c in ops(commands, Flag)] == ["ambiguous_ticket"]
    assert not ops(commands, ProposeClose)


# Emergency
def test_emergency_creates_one_urgent_case_without_health_details(playbook):
    a = Analysis(category="emergency", summary="chest pain, cannot breathe")
    create = only_create(reconcile(guest("I have chest pain"), a, [], playbook, NOW))
    assert create.priority is Priority.urgent and create.title == "Guest emergency"
    assert "chest" not in create.summary.lower()


def test_a_continuing_emergency_updates_instead_of_duplicating(playbook):
    existing = make_case(playbook, "house_info", case_type="emergency")
    a = Analysis(category="emergency")
    commands = reconcile(guest("worse"), a, [existing], playbook, NOW)
    assert [type(c) for c in commands] == [UpdateCase]


# Rule 11: building-wide problems are a parent; affected open cases of the owning team are children
def test_building_emergency_creates_a_multi_unit_parent_and_links_affected_cases(playbook):
    flat_case = make_case(playbook, "no_heating_hot_water", number=7, unit_ids=["unt-6afae923ccc8"])
    unrelated = make_case(playbook, "lockout_access", number=8, unit_ids=["unt-6afae923ccc8"])
    elsewhere = make_case(playbook, "no_heating_hot_water", number=9, unit_ids=["unt-other"])
    a = Analysis(
        category="new_issue",
        case_type_id="building_emergency",
        affected_unit_ids=["unt-6afae923ccc8", "unt-04d1cfc2733a"],
    )
    commands = reconcile(
        guest("no heating in the whole building"),
        a,
        [flat_case, unrelated, elsewhere],
        playbook,
        NOW,
    )
    (create,) = ops(commands, CreateCase)
    assert create.scope is Scope.multi_unit
    assert set(create.unit_ids) == {"unt-6afae923ccc8", "unt-04d1cfc2733a"}
    linked = {c.child_ticket_id for c in ops(commands, LinkCase)}
    assert linked == {flat_case.id}  # not the lockout (other team), not the other building


def test_a_second_report_of_the_building_emergency_updates_the_parent(playbook):
    parent = make_case(playbook, "building_emergency", number=3, unit_ids=["unt-6afae923ccc8"])
    a = Analysis(category="new_issue", case_type_id="building_emergency", summary="still out")
    commands = reconcile(guest("still no water"), a, [parent], playbook, NOW)
    assert not ops(commands, CreateCase) and ops(commands, UpdateCase)


def test_every_command_serialises(playbook):
    """Commands are stored in events: they must round-trip through JSON."""
    a = Analysis(category="new_issue", case_type_id="no_heating_hot_water", summary="x")
    for command in reconcile(guest(), a, [], playbook, NOW):
        assert command.model_dump_json()
