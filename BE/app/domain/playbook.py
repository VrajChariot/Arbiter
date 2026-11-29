"""The playbook: what to do in a case, as validated data. No IO, no vendor SDKs."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, model_validator

from app.domain.enums import HoldKind, Priority, Scope


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Team(_Strict):
    id: str
    name: str
    description: str = ""


class HoldRule(_Strict):
    mode: Literal["none", "propose", "auto"] = "none"  # propose: suggest a hold; auto: place it
    kind: HoldKind = HoldKind.defect
    max_age_hours: int | None = None  # a hold older than this is flagged as overdue


class CaseType(_Strict):
    id: str
    name: str
    description: str  # one line; used as classifier criteria
    signals: list[str]  # how to recognise it (EN, DE and other guest languages)
    scope: Scope
    team: str  # owns the case; Guest Communication always stays responsible for the guest
    notify_teams: list[str] = []  # other teams that take part
    default_priority: Priority
    agent_may_resolve: bool
    steps: list[str]
    escalate_when: list[str]
    closes_when: str  # a case is done only when this holds and the guest has been told
    guest_message: str  # what the guest is told (content guidance, said in the guest's language)
    allow_web_search: bool = False
    internal: bool = False  # never offered to the guest or the agent's menu (e.g. unit_fix)
    unsettled: list[str] = []  # points Arbio's own pages disagree on: never invent an answer
    hold: HoldRule = HoldRule()
    relocation_autonomy: Literal["auto", "require_person"] = "auto"


class EmergencyPolicy(_Strict):
    guest_message: dict[str, str]  # language code -> text; must contain en and de
    # Words that flag a danger to people, per language. A match skips the model entirely.
    keywords: dict[str, list[str]]

    @model_validator(mode="after")
    def _check(self) -> "EmergencyPolicy":
        for lang in ("en", "de"):
            if lang not in self.guest_message:
                raise ValueError(f"emergency.guest_message needs a '{lang}' text")
        for lang, text in self.guest_message.items():
            if "112" not in text:
                raise ValueError(f"emergency.guest_message['{lang}'] must contain 112")
        if not any(self.keywords.values()):
            raise ValueError("emergency.keywords must not be empty")
        return self


class ClosurePolicy(_Strict):
    guest_options: list[str]


class RelocationPolicy(_Strict):
    # Candidate order, best first. Names match app.domain.relocation.RANK_CATEGORIES.
    candidate_order: list[str]
    offer: dict[str, str]  # language -> offer sentence; {unit} is the replacement's name
    downgrade: dict[str, str]  # language -> sentence said when the offer is a downgrade
    checkin_intro: dict[str, str]  # language -> line that opens the new check-in details

    @model_validator(mode="after")
    def _check(self) -> "RelocationPolicy":
        if self.candidate_order != [
            "same_building_same_type",
            "same_building_equal_or_better",
            "nearby_same_category",
            "city",
        ]:
            raise ValueError("relocation.candidate_order must be the four ranks in order")
        for name, table in (
            ("offer", self.offer),
            ("downgrade", self.downgrade),
            ("checkin_intro", self.checkin_intro),
        ):
            for lang in ("en", "de"):
                if not table.get(lang, "").strip():
                    raise ValueError(f"relocation.{name} must contain {lang}")
        if "{unit}" not in self.offer["en"] or "{unit}" not in self.offer["de"]:
            raise ValueError("relocation.offer must use the {unit} placeholder")
        return self


class Playbook(_Strict):
    version: int
    teams: list[Team]
    response_targets: dict[Priority, str]  # how fast each priority is handled (display text)
    # Minutes until a task of that priority is due. null = end of the same working day.
    response_minutes: dict[Priority, int | None]
    guardrails: list[str]  # rules that hold for every case; go into the agent's system prompt
    case_types: list[CaseType]
    emergency: EmergencyPolicy
    unit_closure: ClosurePolicy
    relocation: RelocationPolicy

    @model_validator(mode="after")
    def _check(self) -> "Playbook":
        team_ids = [t.id for t in self.teams]
        if len(set(team_ids)) != len(team_ids):
            raise ValueError("duplicate team ids")
        case_ids = [c.id for c in self.case_types]
        if len(set(case_ids)) != len(case_ids):
            raise ValueError("duplicate case type ids")
        if not self.case_types:
            raise ValueError("at least one case type is required")
        for name, table in (
            ("response_targets", self.response_targets),
            ("response_minutes", self.response_minutes),
        ):
            missing = set(Priority) - set(table)
            if missing:
                raise ValueError(f"{name} missing: {sorted(p.value for p in missing)}")
        if any(m is not None and m < 0 for m in self.response_minutes.values()):
            raise ValueError("response_minutes must not be negative")
        known = set(team_ids)
        for case in self.case_types:
            for team in [case.team, *case.notify_teams]:
                if team not in known:
                    raise ValueError(f"case type '{case.id}': unknown team '{team}'")
        return self

    def case(self, case_id: str) -> CaseType | None:
        return next((c for c in self.case_types if c.id == case_id), None)


def is_internal(playbook: Playbook, case_type_id: str | None) -> bool:
    """True for a case type the agent must not offer to a guest (playbook `internal: true`)."""
    case_type = playbook.case(case_type_id) if case_type_id else None
    return case_type is not None and case_type.internal
