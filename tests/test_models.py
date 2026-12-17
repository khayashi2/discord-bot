"""Tests for database models."""

from db.models import (
    YEAR_STATUSES,
    Base,
    Channel,
    Member,
    Message,
    MessageMention,
    MessageReaction,
    YearStatus,
)


def test_all_models_have_tablenames():
    """Every model should define a __tablename__."""
    models = [Channel, Member, Message]
    for model in models:
        assert hasattr(model, "__tablename__")
        assert isinstance(model.__tablename__, str)


def test_base_metadata_contains_all_tables():
    """Base metadata should register all expected tables."""
    table_names = Base.metadata.tables.keys()
    expected = {"channels", "members", "messages"}
    assert expected.issubset(table_names)


def test_year_status_table_and_primary_key():
    """YearStatus is keyed by (member_id, year) and constrains its status."""
    table = YearStatus.__table__
    assert table.name == "year_statuses"
    assert [c.name for c in table.primary_key.columns] == ["member_id", "year"]
    check_names = {c.name for c in table.constraints if c.name}
    assert "ck_year_statuses_status" in check_names
    assert YEAR_STATUSES == ("active", "inactive", "not_relevant")


def test_year_status_constraint_built_from_year_statuses():
    """The check constraint lists exactly YEAR_STATUSES, matching migration 003."""
    (check,) = [
        c
        for c in YearStatus.__table__.constraints
        if c.name == "ck_year_statuses_status"
    ]
    assert str(check.sqltext) == "status IN ('active','inactive','not_relevant')"


def test_year_status_updated_at_is_required():
    """updated_at is NOT NULL, as set by migration 004."""
    assert YearStatus.__table__.c.updated_at.nullable is False


def test_wrapped_enrichment_schema():
    """Migration 006 adds thread parent_id, reply/count cols, reactions & mentions."""
    assert "parent_id" in Channel.__table__.c
    for col in (
        "reply_to_message_id",
        "reply_to_author_id",
        "attachment_count",
        "mention_count",
        "reaction_count",
    ):
        assert col in Message.__table__.c

    assert MessageReaction.__tablename__ == "message_reactions"
    assert [c.name for c in MessageReaction.__table__.primary_key.columns] == [
        "message_id",
        "emoji",
    ]
    assert MessageMention.__tablename__ == "message_mentions"
    assert [c.name for c in MessageMention.__table__.primary_key.columns] == [
        "message_id",
        "mentioned_member_id",
    ]
