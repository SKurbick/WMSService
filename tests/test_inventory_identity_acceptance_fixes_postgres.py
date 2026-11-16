"""Permanent B.1/B.2/B.3 regression; only disposable PostgreSQL fixtures."""
# ruff: noqa: F811
import os
import json
from decimal import Decimal

import asyncpg
import pytest

from app.core.services.inventory_identity_service import InventoryIdentityService
from app.core.inventory_resolution import operator_guidance
from app.shared.config import settings
from test_inventory_documents_postgres import BASE, cmd, physical_state, inventory_env  # noqa: F401
from test_inventory_freeze_postgres import freeze_env  # noqa: F401
from test_inventory_physical_apply_postgres import (
    physical_env,  # noqa: F401
    submit_preview,
    approval,
)  # noqa: F401
from test_inventory_deployment_postgres import (
    runtime_env,  # noqa: F401
    migration_env,  # noqa: F401
    legacy_template,  # noqa: F401
)  # noqa: F401
from test_inventory_identities_postgres import (
    ROOT,
    identity_env,  # noqa: F401
    document,
    action,
    container,
    container_scan,
    kiz_scan,
    scan_count,
    loose_counts,
    apply,
)  # noqa: F401

FORWARD = ROOT / "scripts/migrations/20261113_fix_inventory_identity_application.sql"


async def snapshot_objects(pool):
    tables = [
        "containers",
        "container_contents",
        "kiz_operations",
        "kiz_operation_items",
        "container_operations",
        "container_operation_items",
        "inventory_identity_actions",
        "inventory_identity_movement_links",
        "inventory_applications",
        "inventory_application_movements",
        "inventory_application_components",
        "inventory_location_claims",
        "inventory_location_fences",
        "inventory_freezes",
    ]
    async with pool.acquire() as c:
        return [
            await c.fetchval(
                f"SELECT coalesce(jsonb_agg(to_jsonb(t) ORDER BY to_jsonb(t)::text),'[]'::jsonb)::text FROM wms.{table} t"
            )
            for table in tables
        ]


@pytest.mark.parametrize(
    "scenario", ["stable", "move_out", "move_in", "fill", "extract", "new_row", "active_loose"]
)
async def test_exact_loose_adjustment_after_controlled_actions(identity_env, scenario):
    env = identity_env
    if scenario != "active_loose":
        cid = await container(env, qty="2", codes=[] if scenario == "fill" else ["IDENTITY-A"])
    if scenario == "move_in":
        async with env["pool"].acquire() as c:
            await c.execute(
                "INSERT INTO wms.movements(movement_type,product_id,to_location_id,quantity) VALUES('receive','inv-a',$1,3)",
                env["empty"],
            )
    if scenario == "new_row":
        async with env["pool"].acquire() as c:
            destination = await c.fetchval(
                "SELECT location_code FROM wms.locations WHERE location_id=$1", env["empty"]
            )
        r = await env["client"].post(
            "/api/container-operations/move",
            json=dict(
                source_system="test",
                external_operation_id="seed-new-row",
                author="test",
                container_id=cid,
                to_location_code=destination,
            ),
        )
        assert r.status_code == 201, r.text
    doc = await document(env, containers=True)
    quantities = {("inv-a", env["zone"]): "7"}
    if scenario == "active_loose":
        scans = [kiz_scan(env)]
        quantities[("inv-a", env["zone"])] = "8"
    elif scenario in ("move_out", "move_in"):
        scans = [
            container_scan(env, "2", location="empty"),
            kiz_scan(env, holder="IDENTITY-C", location="empty"),
        ]
        if scenario == "move_in":
            quantities = {("inv-a", env["zone"]): "8", ("inv-a", env["empty"]): "2"}
    elif scenario == "fill":
        scans = [container_scan(env, "3"), kiz_scan(env, holder="IDENTITY-C")]
        quantities[("inv-a", env["zone"])] = "6"
    elif scenario == "extract":
        scans = [container_scan(env, "1"), kiz_scan(env)]
    elif scenario == "new_row":
        scans = [container_scan(env, "0", location="empty"), kiz_scan(env, location="empty")]
        r = await env["client"].post(
            f"{BASE}/{doc['document_id']}/items",
            json=cmd(doc, product_id="inv-a", location_id=env["empty"]),
        )
        assert r.status_code == 201, r.text
        doc = r.json()["document"]
        quantities = {("inv-a", env["zone"]): "8", ("inv-a", env["empty"]): "2"}
    else:
        scans = [container_scan(env, "2"), kiz_scan(env, holder="IDENTITY-C")]
    doc, plan, _ = await scan_count(env, doc, scans)
    assert not plan["conflicts"], plan
    doc = await loose_counts(env, doc, quantities)
    async with env["pool"].acquire() as c:
        baseline_kiz = await c.fetchval(
            "SELECT jsonb_agg(to_jsonb(k) ORDER BY kiz_id)::text FROM wms.kiz k"
        )
        baseline_contents = await c.fetchval(
            "SELECT jsonb_agg(to_jsonb(t) ORDER BY content_id)::text FROM wms.container_contents t"
        )
    result, request = await apply(env, doc)
    adjustments = [m for m in result["movements"] if m["movement_type"] == "adjust"]
    assert len(adjustments) == 1
    assert adjustments[0]["quantity"] == "1.00"
    assert adjustments[0]["source_type"] == "inventory_document"
    assert (
        result["preparation"]["identity_plan"]["operator_guidance"]["state"]
        == "no_unresolved_conflicts"
    )
    assert (
        await env["client"].post(f"{BASE}/{doc['document_id']}/apply", json=request)
    ).json() == result
    async with env["pool"].acquire() as c:
        for (pid, loc), qty in quantities.items():
            physical = await c.fetchval(
                "SELECT coalesce(sum(quantity),0) FROM wms.inventory WHERE product_id=$1 AND location_id=$2 AND status='available' AND container_code IS NULL",
                pid,
                loc,
            )
            active = await c.fetchval(
                "SELECT count(*) FROM wms.kiz WHERE product_id=$1 AND location_id=$2 AND lifecycle_status='active' AND container_id IS NULL",
                pid,
                loc,
            )
            assert physical - active == Decimal(qty)
        assert await c.fetchval("SELECT count(*) FROM wms.check_kiz_holder_integrity()") == 0
        if scenario == "stable":
            assert baseline_kiz == await c.fetchval(
                "SELECT jsonb_agg(to_jsonb(k) ORDER BY kiz_id)::text FROM wms.kiz k"
            )
            assert baseline_contents == await c.fetchval(
                "SELECT jsonb_agg(to_jsonb(t) ORDER BY content_id)::text FROM wms.container_contents t"
            )
            assert (
                await c.fetchval(
                    "SELECT quantity FROM wms.inventory WHERE container_code='IDENTITY-C'"
                )
                == 2
            )


@pytest.mark.parametrize("scenario", ["stable", "fill", "extract"])
async def test_nonowner_exact_loose_with_container(
    identity_env, runtime_env, scenario
):  # noqa: F811
    env = identity_env
    await container(env, qty="2", codes=[] if scenario == "fill" else ["IDENTITY-A"])
    doc = await document(env, containers=True)
    total = {"stable": "2", "fill": "3", "extract": "1"}[scenario]
    holder = None if scenario == "extract" else "IDENTITY-C"
    doc, plan, _ = await scan_count(
        env, doc, [container_scan(env, total), kiz_scan(env, holder=holder)]
    )
    assert not plan["conflicts"], plan
    doc = await loose_counts(env, doc, {("inv-a", env["zone"]): "6" if scenario == "fill" else "7"})
    result, _ = await apply(env, doc)
    assert sum(m["movement_type"] == "adjust" for m in result["movements"]) == 1
    async with runtime_env["pool"].acquire() as c:
        assert not await c.fetchval("SELECT rolsuper FROM pg_roles WHERE rolname=current_user")


@pytest.mark.parametrize("quantity", ["0", "1", "2"])
async def test_container_actual_is_at_least_unique_identified(identity_env, quantity):
    env = identity_env
    async with env["pool"].acquire() as c:
        location = await c.fetchval(
            "SELECT location_code FROM wms.locations WHERE location_id=$1", env["zone"]
        )
    r = await env["client"].post(
        "/api/kiz/assign",
        json=dict(kiz_code="SECOND", product_id="inv-a", location_code=location, author="test"),
    )
    assert r.status_code == 201, r.text
    await container(env, qty="2", codes=["IDENTITY-A", "SECOND"])
    doc = await document(env, containers=True)
    doc, plan, _ = await scan_count(
        env,
        doc,
        [
            container_scan(env, quantity),
            kiz_scan(env, holder="IDENTITY-C"),
            kiz_scan(env, holder="IDENTITY-C", code="SECOND"),
        ],
    )
    conflicts = [
        c for c in plan["conflicts"] if c["reason"] == "container_actual_less_than_identified"
    ]
    assert bool(conflicts) == (Decimal(quantity) < 2)
    if conflicts:
        assert conflicts[0]["identified_quantity"] == 2
        assert plan["operator_guidance"]["requires_final_recount"]
    doc = await loose_counts(env, doc, {("inv-a", env["zone"]): str(10 - Decimal(quantity))})
    doc, prep = await submit_preview(env, doc)
    assert prep["can_apply"] == (Decimal(quantity) == 2)


async def test_normalized_duplicate_is_one_identified_unit(identity_env):
    env = identity_env
    prefix = "D" * 24
    async with env["pool"].acquire() as c:
        location = await c.fetchval(
            "SELECT location_code FROM wms.locations WHERE location_id=$1", env["zone"]
        )
    r = await env["client"].post(
        "/api/kiz/assign",
        json=dict(
            kiz_code=prefix + "seed", product_id="inv-a", location_code=location, author="test"
        ),
    )
    assert r.status_code == 201, r.text
    await container(env, qty="2", codes=[prefix])
    doc = await document(env, containers=True)
    doc, plan, _ = await scan_count(
        env,
        doc,
        [
            kiz_scan(env),
            container_scan(env, "1"),
            kiz_scan(env, holder="IDENTITY-C", code=prefix + "a"),
            kiz_scan(env, holder="IDENTITY-C", code=prefix + "b"),
        ],
    )
    assert any(c["reason"] == "duplicate_scan" for c in plan["conflicts"])
    assert not any(
        c["reason"] == "container_actual_less_than_identified" for c in plan["conflicts"]
    )


async def test_preview_revalidates_old_completed_count(identity_env, monkeypatch):
    env = identity_env
    await container(env, qty="1", codes=["IDENTITY-A"])
    doc = await document(env, containers=True)
    original = InventoryIdentityService.plan

    async def legacy_plan(self, *args, **kwargs):
        plan = await original(self, *args, **kwargs)
        plan["conflicts"] = []
        plan["actions"] = [
            dict(kind="extract", container_id=1, product_id="inv-a", quantity="1", kiz_codes=[])
        ]
        plan["unidentified_changes"] = [
            dict(product_id="inv-a", location_id=env["zone"], quantity="1")
        ]
        return plan

    with monkeypatch.context() as patch:
        patch.setattr(InventoryIdentityService, "plan", legacy_plan)
        doc, _, count_id = await scan_count(
            env, doc, [container_scan(env, "0"), kiz_scan(env, holder="IDENTITY-C")]
        )
    doc = await loose_counts(env, doc, {("inv-a", env["zone"]): "10"})
    doc, prep = await submit_preview(env, doc)
    assert not prep["can_apply"]
    assert "container_actual_less_than_identified" in prep["blockers"]
    async with env["pool"].acquire() as c:
        recorded = json.loads(
            await c.fetchval(
                "SELECT result FROM wms.inventory_identity_counts WHERE count_id=$1", count_id
            )
        )
        assert recorded["conflicts"] == []  # No rewrite of historical evidence.


@pytest.mark.parametrize("fault", ["last", "deferred", "projection"])
async def test_new_exact_loose_failure_is_fully_atomic(identity_env, fault):
    env = identity_env
    await container(env, qty="2", codes=["IDENTITY-A"])
    async with env["pool"].acquire() as c:
        await c.execute(
            "INSERT INTO wms.movements(movement_type,product_id,to_location_id,quantity) VALUES('receive','inv-b',$1,3)",
            env["zone"],
        )
    doc = await document(env, containers=True)
    doc, _, _ = await scan_count(env, doc, [container_scan(env, "1"), kiz_scan(env)])
    doc = await loose_counts(env, doc, {("inv-a", env["zone"]): "7", ("inv-b", env["zone"]): "2"})
    doc, prep = await submit_preview(env, doc)
    assert prep["can_apply"], prep
    doc = (await action(env, doc, "freeze/ready", submitted_revision=doc["submitted_revision"]))[
        "document"
    ]
    before = await physical_state(env["pool"])
    objects = await snapshot_objects(env["pool"])
    async with env["pool"].acquire() as c:
        if fault == "projection":
            await c.execute(
                """CREATE FUNCTION wms.test_exact_tail() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN
             IF NEW.source_type='inventory_document' THEN UPDATE wms.inventory SET quantity=quantity+1 WHERE product_id=NEW.product_id AND location_id=NEW.from_location_id AND container_code IS NULL; END IF; RETURN NEW; END $$;
             CREATE TRIGGER zz_exact_tail AFTER INSERT ON wms.movements FOR EACH ROW EXECUTE FUNCTION wms.test_exact_tail();"""
            )
        else:
            timing = (
                "CREATE CONSTRAINT TRIGGER test_exact_tail AFTER INSERT ON wms.movements DEFERRABLE INITIALLY DEFERRED"
                if fault == "deferred"
                else "CREATE TRIGGER test_exact_tail BEFORE INSERT ON wms.movements"
            )
            await c.execute(
                """CREATE FUNCTION wms.test_exact_tail() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN
              IF NEW.source_type='inventory_document' AND NEW.product_id='inv-b' THEN RAISE EXCEPTION USING ERRCODE='P7603',MESSAGE='tail failure'; END IF; RETURN NEW; END $$; """
                + timing
                + " FOR EACH ROW EXECUTE FUNCTION wms.test_exact_tail();"
            )
    r = await env["client"].post(f"{BASE}/{doc['document_id']}/apply", json=approval(doc))
    assert r.status_code == 409, r.text
    assert before == await physical_state(env["pool"])
    assert objects == await snapshot_objects(env["pool"])


@pytest.mark.parametrize(
    "roster",
    [
        "",
        "[]",
        "{}",
        "null",
        "true",
        "not-json",
        "[{}]",
        '[{"role":"not_a_runtime_role_20261113","profile":"inventory"}]',
        '[{"role":"postgres","profile":"invalid"}]',
    ],
)
async def test_preflight_invalid_roster_is_p7605(identity_env, roster):
    async with identity_env["pool"].acquire() as c:
        async with c.transaction(readonly=True):
            await c.execute(
                "SELECT set_config('wms.inventory_runtime_roles',$1,true),set_config('wms.inventory_grant_runtime_privileges','off',true)",
                roster,
            )
            with pytest.raises(asyncpg.PostgresError) as error:
                async with c.transaction():
                    await c.execute("SELECT wms.inventory_identity_runtime_privileges()")
            assert error.value.sqlstate == "P7605"


async def test_valid_preflight_check_only_does_not_change_acls(identity_env):
    async with identity_env["pool"].acquire() as c:
        assert await c.fetchval(
            """SELECT NOT EXISTS (
                SELECT 1 FROM pg_proc p,
                LATERAL aclexplode(coalesce(p.proacl,acldefault('f',p.proowner))) a
                WHERE p.oid='wms.inventory_identity_loose_effect(bigint,varchar,bigint)'::regprocedure
                  AND a.grantee=0 AND a.privilege_type='EXECUTE')"""
        )
        query = "SELECT jsonb_agg(jsonb_build_array(c.oid,c.relacl::text) ORDER BY c.oid)::text FROM pg_class c WHERE c.relnamespace='wms'::regnamespace"
        before = await c.fetchval(query)
        async with c.transaction(readonly=True):
            role = await c.fetchval("SELECT current_user")
            await c.execute(
                "SELECT set_config('wms.inventory_runtime_roles',$1,true),set_config('wms.inventory_grant_runtime_privileges','off',true)",
                json.dumps(
                    [dict(role=role, profile="inventory"), dict(role=role, profile="writer")]
                ),
            )
            await c.execute("SELECT wms.inventory_identity_runtime_privileges()")
        assert before == await c.fetchval(query)


@pytest.fixture
async def old_identity_env(migration_env, monkeypatch):  # noqa: F811
    env = migration_env
    async with env["pool"].acquire() as c:
        for name in [
            "20261030_add_inventory_location_freeze.sql",
            "20261030_add_inventory_physical_apply.sql",
            "20261105_add_inventory_identity_counts.sql",
        ]:
            await c.execute((ROOT / "scripts/migrations" / name).read_text())
        await c.execute(
            "INSERT INTO wms.kiz(kiz_code,product_id,location_id,lifecycle_status,created_by) VALUES('IDENTITY-A','inv-a',$1,'active','test')",
            env["zone"],
        )
    monkeypatch.setattr(settings, "INVENTORY_FREEZE_ENABLED", True)
    monkeypatch.setattr(settings, "INVENTORY_APPLY_ENABLED", True)
    return env


async def test_forward_upgrade_preserves_document_and_blocks_before_install(old_identity_env):
    env = old_identity_env
    await container(env, qty="2", codes=["IDENTITY-A"])
    doc = await document(env, containers=True)
    doc, _, _ = await scan_count(
        env, doc, [container_scan(env, "2"), kiz_scan(env, holder="IDENTITY-C")]
    )
    doc = await loose_counts(env, doc, {("inv-a", env["zone"]): "7"})
    doc, prep = await submit_preview(env, doc)
    assert (
        not prep["can_apply"]
        and "inventory_identity_correction_upgrade_required" in prep["blockers"]
    )
    before = await physical_state(env["pool"])
    async with env["pool"].acquire() as c:
        await c.execute(FORWARD.read_text())
    assert before == await physical_state(env["pool"])
    doc = await action(env, doc, "return-to-count", reason="installed forward contract")
    doc, _, _ = await scan_count(
        env, doc, [container_scan(env, "2"), kiz_scan(env, holder="IDENTITY-C")]
    )
    doc = await loose_counts(env, doc, {("inv-a", env["zone"]): "7"})
    result, _ = await apply(env, doc)
    assert result["applied"]


async def test_forward_refuses_unknown_function_and_rolls_back(old_identity_env):
    async with old_identity_env["pool"].acquire() as c:
        signature = "wms.inventory_identity_runtime_privileges()"
        definition = await c.fetchval("SELECT pg_get_functiondef($1::regprocedure)", signature)
        await c.execute(definition.replace("BEGIN", "BEGIN\n -- unsupported drift", 1))
        before = await c.fetchval(
            "SELECT pg_get_functiondef('wms.apply_strict_inventory_source_adjustment(wms.movements)'::regprocedure)"
        )
        with pytest.raises(asyncpg.PostgresError) as error:
            await c.execute(FORWARD.read_text())
        assert error.value.sqlstate == "P7604"
        await c.execute("ROLLBACK")
        assert before == await c.fetchval(
            "SELECT pg_get_functiondef('wms.apply_strict_inventory_source_adjustment(wms.movements)'::regprocedure)"
        )
        assert not await c.fetchval(
            "SELECT to_regprocedure('wms.inventory_identity_loose_effect(bigint,character varying,bigint)') IS NOT NULL"
        )


@pytest.mark.parametrize(
    "conflict,state",
    [
        (dict(reason="missing_kiz", code="A", container_id=None), "manual_resolution_available"),
        (dict(reason="unknown_kiz", code="A"), "manual_resolution_available"),
        (
            dict(
                reason="kiz_lifecycle_requires_explicit_resolution", status="registered", code="A"
            ),
            "manual_resolution_available",
        ),
        (dict(reason="kiz_outside_scope_or_sku", code="A"), "manual_resolution_available"),
        (dict(reason="missing_container", qr="C"), "manual_escalation_required"),
        (dict(reason="container_unknown_or_outside_scope", qr="C"), "manual_resolution_available"),
        (dict(reason="blocked_container", qr="C"), "manual_escalation_required"),
        (
            dict(reason="kiz_lifecycle_requires_explicit_resolution", status="shipped", code="A"),
            "manual_escalation_required",
        ),
        (dict(reason="duplicate_scan", kind="kiz", code="A"), "recount_required"),
    ],
)
def test_operator_matrix(conflict, state):
    guide = operator_guidance([conflict])
    assert guide["issues"][0]["resolution_state"] == state
    assert guide["requires_final_recount"]
    assert guide["manual_escalation_required"] == (state == "manual_escalation_required")
    assert not any("DELETE" in op for op in guide["issues"][0]["allowed_operations"])


async def test_close_without_apply_preserves_unresolved_guidance(identity_env):
    env = identity_env
    await container(env, qty="0")
    doc = await document(env, containers=True)
    doc, plan, _ = await scan_count(env, doc, [kiz_scan(env)])
    assert plan["operator_guidance"]["manual_escalation_required"]
    before = await physical_state(env["pool"])
    doc = (await action(env, doc, "freeze/release", reason="missing QR unresolved"))["document"]
    doc = await action(
        env, doc, "close-without-adjustment", reason="Unresolved missing QR: escalation"
    )
    assert doc["status"] == "closed_without_adjustment"
    history = (await env["client"].get(f"{BASE}/{doc['document_id']}/identities")).json()
    assert history["attempts"][0]["result"]["operator_guidance"]["manual_escalation_required"]
    assert before == await physical_state(env["pool"])


@pytest.mark.parametrize("actual", ["0", "7.25", "9.25"])
async def test_exact_decimal_shortage_surplus_and_zero_preserve_container(identity_env, actual):
    env = identity_env
    await container(env, qty="2", codes=["IDENTITY-A"])
    doc = await document(env, containers=True)
    doc, _, _ = await scan_count(
        env, doc, [container_scan(env, "2"), kiz_scan(env, holder="IDENTITY-C")]
    )
    doc = await loose_counts(env, doc, {("inv-a", env["zone"]): actual})
    result, _ = await apply(env, doc)
    adjust = [m for m in result["movements"] if m["movement_type"] == "adjust"]
    assert len(adjust) == 1 and Decimal(adjust[0]["quantity"]) == abs(Decimal(actual) - 8)
    async with env["pool"].acquire() as c:
        assert await c.fetchval(
            "SELECT coalesce(sum(quantity),0) FROM wms.inventory WHERE product_id='inv-a' AND location_id=$1 AND container_code IS NULL",
            env["zone"],
        ) == Decimal(actual)
        assert (
            await c.fetchval("SELECT quantity FROM wms.inventory WHERE container_code='IDENTITY-C'")
            == 2
        )
        assert await c.fetchval("SELECT count(*) FROM wms.check_kiz_holder_integrity()") == 0


async def test_container_identified_cardinality_is_per_sku(identity_env):
    env = identity_env
    async with env["pool"].acquire() as c:
        await c.execute(
            "INSERT INTO wms.movements(movement_type,product_id,to_location_id,quantity) VALUES('receive','inv-b',$1,3)",
            env["zone"],
        )
        location = await c.fetchval(
            "SELECT location_code FROM wms.locations WHERE location_id=$1", env["zone"]
        )
    r = await env["client"].post(
        "/api/kiz/assign",
        json=dict(kiz_code="SKU-B", product_id="inv-b", location_code=location, author="test"),
    )
    assert r.status_code == 201, r.text
    cid = await container(env, qty="2", codes=["IDENTITY-A"])
    r = await env["client"].post(
        "/api/container-operations/fill",
        json=dict(
            source_system="test",
            external_operation_id="seed-b",
            author="test",
            container_id=cid,
            items=[
                dict(external_line_id="b", product_id="inv-b", quantity="1", kiz_codes=["SKU-B"])
            ],
        ),
    )
    assert r.status_code == 201, r.text
    doc = await document(env, containers=True)
    doc, plan, _ = await scan_count(
        env,
        doc,
        [
            dict(
                kind="container",
                container_qr="IDENTITY-C",
                location_id=env["zone"],
                contents=[
                    dict(product_id="inv-a", quantity="1"),
                    dict(product_id="inv-b", quantity="1"),
                ],
            ),
            kiz_scan(env, holder="IDENTITY-C"),
            kiz_scan(env, holder="IDENTITY-C", code="SKU-B"),
        ],
    )
    assert not plan["conflicts"], plan
    doc = await loose_counts(env, doc, {("inv-a", env["zone"]): "9", ("inv-b", env["zone"]): "2"})
    result, _ = await apply(env, doc)
    assert len(result["movements"]) == 2


async def test_invalid_holder_is_not_counted_as_valid_container_identity(identity_env):
    env = identity_env
    await container(env, qty="1", codes=["IDENTITY-A"])
    doc = await document(env, containers=True)
    doc, plan, _ = await scan_count(
        env, doc, [container_scan(env, "0"), kiz_scan(env, holder="IDENTITY-C", location="empty")]
    )
    assert any(
        c["reason"] == "container_holder_scan_missing_or_wrong_location" for c in plan["conflicts"]
    )
    assert not any(
        c["reason"] == "container_actual_less_than_identified" for c in plan["conflicts"]
    )
    doc = await loose_counts(env, doc)
    _, prep = await submit_preview(env, doc)
    assert not prep["can_apply"]


async def test_missing_roster_on_new_connection_is_rejected(identity_env):
    async with identity_env["pool"].acquire() as c:
        db = await c.fetchval("SELECT current_database()")
    c = await asyncpg.connect(os.environ["KIZ_TEST_DSN"], database=db)
    try:
        assert (
            await c.fetchval("SELECT current_setting('wms.inventory_runtime_roles',true)") is None
        )
        with pytest.raises(asyncpg.PostgresError) as error:
            await c.execute("SELECT wms.inventory_identity_runtime_privileges()")
        assert error.value.sqlstate == "P7605"
    finally:
        await c.close()


async def test_invalid_roster_rolls_back_whole_forward_upgrade(old_identity_env):
    async with old_identity_env["pool"].acquire() as c:
        before = await c.fetchval(
            "SELECT pg_get_functiondef('wms.apply_strict_inventory_source_adjustment(wms.movements)'::regprocedure)"
        )
        roster = await c.fetchval("SELECT current_setting('wms.inventory_runtime_roles')")
        await c.execute("SET wms.inventory_runtime_roles='[]'")
        try:
            with pytest.raises(asyncpg.PostgresError) as error:
                await c.execute(FORWARD.read_text())
            assert error.value.sqlstate == "P7605"
            await c.execute("ROLLBACK")
            assert before == await c.fetchval(
                "SELECT pg_get_functiondef('wms.apply_strict_inventory_source_adjustment(wms.movements)'::regprocedure)"
            )
            assert not await c.fetchval(
                "SELECT to_regprocedure('wms.inventory_identity_loose_effect(bigint,character varying,bigint)') IS NOT NULL"
            )
        finally:
            await c.execute("SELECT set_config('wms.inventory_runtime_roles',$1,false)", roster)


def test_projection_checks_ordered_capacity_not_only_final_sum():
    identity = dict(
        current=dict(containers=[dict(container_id=1, effective_location_id=1)]),
        plan=dict(
            actions=[
                dict(kind="extract", product_id="A", container_id=1, quantity="1", kiz_codes=[]),
                dict(kind="fill", product_id="A", container_id=1, quantity="1", kiz_codes=[]),
            ]
        ),
    )
    active, delta, valid = InventoryIdentityService.projected_loose(
        identity, "A", 1, "L1", 0, Decimal("99999999.99")
    )
    assert active == 0 and delta == 0 and not valid
