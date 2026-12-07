"""Tests for database models."""

from db.models import YEAR_STATUSES, Base, Channel, Member, Message, YearStatus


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
