from app.domain.attention import AttentionFacts, in_queue, score_attention
from app.domain.enums import Priority


def facts(**overrides) -> AttentionFacts:
    base = dict(
        emergency=False,
        human_owned=False,
        owner_user_id=None,
        attention_reason=None,
        max_open_priority=None,
        confidence=0.9,
        frustration=0.0,
        has_open_ticket=False,
    )
    base.update(overrides)
    return AttentionFacts(**base)


def test_emergency_outranks_everything():
    score = score_attention(facts(emergency=True, max_open_priority=Priority.urgent))
    assert score.score >= 1000
    assert "emergency" in score.chips


def test_unowned_human_conversation_needs_an_owner():
    score = score_attention(facts(human_owned=True, owner_user_id=None))
    assert "needs owner" in score.chips


def test_low_confidence_and_frustration_add_chips():
    score = score_attention(facts(confidence=0.4, frustration=0.8))
    assert "low confidence" in score.chips
    assert "frustrated" in score.chips


def test_playbook_escalation_reason_scores_higher_than_plain_reason():
    plain = score_attention(facts(attention_reason="Guest waiting"))
    escalated = score_attention(facts(attention_reason="Playbook escalation rule"))
    assert escalated.score > plain.score


def test_quiet_conversation_is_not_in_queue():
    assert not in_queue(facts())
    assert in_queue(facts(has_open_ticket=True))
