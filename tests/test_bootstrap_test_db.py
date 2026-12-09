"""Safety checks for the explicit, empty-database-only test bootstrap."""

import pytest

from scripts.bootstrap_test_db import (
    in_transaction_sql,
    schema_steps,
    validate_target,
)


def config(database="test_wms", user="tester", port="5432"):
    return dict(
        DB_HOST="localhost",
        DB_PORT=port,
        DB_USER=user,
        DB_PASSWORD="not-a-real-password",
        DB_NAME=database,
    )


def test_target_cannot_be_application_database_even_with_different_user():
    with pytest.raises(ValueError, match="application .env database"):
        validate_target(config(), "test_wms", config(user="another_user"))


@pytest.mark.parametrize(
    "database,expected",
    [
        ("wms", "wms"),
        ("test_one", "test_other"),
    ],
)
def test_target_requires_explicit_matching_test_database(database, expected):
    with pytest.raises(ValueError, match="explicitly named test database"):
        validate_target(config(database), expected, {})


def test_test_database_on_same_server_is_allowed():
    options = validate_target(config(), "test_wms", config(database="production"))
    assert options["database"] == "test_wms"
    assert options["port"] == 5432


def test_preflight_assertions_survive_outer_transaction_adaptation():
    sql = """BEGIN TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY;
SET TRANSACTION READ ONLY;
DO $$
BEGIN
    RAISE EXCEPTION 'a failed prerequisite';
END $$;
ROLLBACK;
"""
    result = in_transaction_sql(sql)
    assert "READ ONLY" not in result
    assert "ROLLBACK;" not in result
    assert "BEGIN\n    RAISE EXCEPTION 'a failed prerequisite';\nEND $$;" in result


def test_schema_includes_all_current_features_without_external_writers():
    steps = schema_steps()
    public = steps[0][1]
    for table in ("products", "users", "user_permissions", "supply_to_sellers_warehouse"):
        assert f"CREATE TABLE public.{table} (" in public
    assert "public.assembly_task" not in public
    assert "public.insert_default_current_balance()" not in public
    assert "public.update_products_timestamp()" not in public
    sql = "\n".join(content for _, content in steps)
    for table in ("kiz_activation_messages", "container_label_batches", "fbs_tasks"):
        assert f"CREATE TABLE wms.{table} (" in sql
    assert "CREATE VIEW wms.receipt_documents AS" in sql
    assert "CREATE EXTENSION ltree WITH SCHEMA wms" in sql
    assert "CREATE TRIGGER trg_update_inventory_from_movement" in sql
