import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from app.adapters.arbio_import import import_arbio, load_arbio
from app.adapters.arbio_people import SeedUser
from app.adapters.db.models import AuthSession, KnowledgeItem, SessionKind, User
from app.auth.passwords import hash_password
from app.auth.tokens import hash_token
from app.cli import apply_staff
from app.domain.auth import Role

OLD_HASH = hash_password("old password")
NEW_HASH = hash_password("new password")


async def _user(db, email, role, password_hash=OLD_HASH) -> User:
    user = User(email=email, name=email, role=role, team="t", password_hash=password_hash)
    db.add(user)
    await db.flush()
    return user


async def _session(db, user: User) -> str:
    raw = uuid.uuid4().hex
    db.add(
        AuthSession(
            token_hash=hash_token(raw),
            kind=SessionKind.staff,
            user_id=user.id,
            expires_at=datetime.now(UTC) + timedelta(hours=1),
        )
    )
    await db.flush()
    return raw


def _seed(email, role) -> SeedUser:
    return SeedUser(email=email, name=email, role=role, team="t", phone=None)


async def _revoked(db, raw: str) -> bool:
    row = (
        await db.execute(select(AuthSession).where(AuthSession.token_hash == hash_token(raw)))
    ).scalar_one()
    return row.revoked_at is not None


async def test_reseed_keeps_existing_password_hash(db):
    await _user(db, "a@x.test", Role.specialist)
    await db.commit()
    await apply_staff(db, [_seed("a@x.test", Role.manager)], NEW_HASH)
    await db.commit()
    db.expire_all()
    user = (await db.execute(select(User).where(User.email == "a@x.test"))).scalar_one()
    assert user.password_hash == OLD_HASH and user.role is Role.manager


async def test_role_change_to_field_revokes_sessions_and_login(db):
    user = await _user(db, "b@x.test", Role.specialist)
    raw = await _session(db, user)
    await db.commit()
    await apply_staff(db, [_seed("b@x.test", Role.field)], NEW_HASH)
    await db.commit()
    db.expire_all()
    user = (await db.execute(select(User).where(User.email == "b@x.test"))).scalar_one()
    assert user.role is Role.field and user.password_hash is None
    assert await _revoked(db, raw)


async def test_removed_staff_loses_sessions_and_login(db):
    kept = await _user(db, "keep@x.test", Role.specialist)
    gone = await _user(db, "gone@x.test", Role.manager)
    kept_raw = await _session(db, kept)
    gone_raw = await _session(db, gone)
    await db.commit()
    removed = await apply_staff(db, [_seed("keep@x.test", Role.specialist)], NEW_HASH)
    await db.commit()
    assert removed == ["gone@x.test"]
    assert await _revoked(db, gone_raw)
    assert not await _revoked(db, kept_raw)
    gone = (await db.execute(select(User).where(User.email == "gone@x.test"))).scalar_one()
    assert gone.password_hash is None


async def test_reseed_is_idempotent(db):
    await _user(db, "c@x.test", Role.specialist)
    await db.commit()
    people = [_seed("c@x.test", Role.specialist), _seed("d@x.test", Role.field)]
    for _ in range(2):
        assert await apply_staff(db, people, NEW_HASH) == []
        await db.commit()
    db.expire_all()
    rows = {u.email: u for u in (await db.execute(select(User))).scalars()}
    assert set(rows) == {"c@x.test", "d@x.test"}
    assert rows["c@x.test"].password_hash == OLD_HASH
    assert rows["d@x.test"].password_hash is None


async def test_import_prunes_knowledge_that_no_longer_qualifies(db):
    ds = load_arbio("data/arbio")
    await import_arbio(db, ds)
    await db.commit()
    before = {k.id for k in (await db.execute(select(KnowledgeItem))).scalars()}
    assert before
    dropped = next(iter(before))
    ds.knowledge = [
        {**k, "aiEligible": False} if k["resourceId"] == dropped else k for k in ds.knowledge
    ]
    db.add(KnowledgeItem(id="stale-entry", title="old", body="old"))
    await db.commit()

    await import_arbio(db, ds)
    await db.commit()
    db.expire_all()
    after = {k.id for k in (await db.execute(select(KnowledgeItem))).scalars()}
    assert after == before - {dropped}

    await import_arbio(db, ds)  # idempotent
    await db.commit()
    assert {k.id for k in (await db.execute(select(KnowledgeItem))).scalars()} == after
