"""Receipt integrity and lossless transfer contracts for test stand seeding."""

from decimal import Decimal

import pytest

from scripts.seed_test_db import decode_records, validate_documents


def receipt(product="a", quantity="3", guid="document-a"):
    return dict(guid=guid, product_id=product, quantity=Decimal(quantity), event_status="Проведён")


def history(product="a", quantity="3", valid=True, guid="document-a"):
    return dict(guid=guid, local_vendor_code=product, quantity=Decimal(quantity), is_valid=valid)


def test_current_revision_reconciles_without_summing_old_revisions_into_stock():
    validate_documents([receipt()], [history(quantity="5", valid=False), history()], [{"id": "a"}])


def test_partial_document_is_rejected_if_another_current_line_is_missing():
    with pytest.raises(ValueError, match="does not match"):
        validate_documents(
            [receipt()], [history(), history(product="b")], [{"id": "a"}, {"id": "b"}]
        )


@pytest.mark.parametrize(
    "receipts,legacy,products",
    [
        ([receipt()], [], [{"id": "a"}]),
        ([receipt()], [history()], []),
        ([receipt(), receipt()], [history()], [{"id": "a"}]),
        ([receipt(quantity="-1")], [history()], [{"id": "a"}]),
        ([receipt()], [history(quantity="2")], [{"id": "a"}]),
    ],
)
def test_invalid_or_incomplete_document_cannot_seed_stock(receipts, legacy, products):
    with pytest.raises(ValueError):
        validate_documents(receipts, legacy, products)


def test_unposted_document_is_rejected():
    row = receipt()
    row["event_status"] = "Не проведён"
    with pytest.raises(ValueError, match="not posted"):
        validate_documents([row], [history()], [{"id": "a"}])


def test_all_document_lines_and_revision_history_are_preserved():
    validate_documents(
        [receipt(), receipt(product="b", quantity="2")],
        [history(quantity="5", valid=False), history(), history(product="b", quantity="2")],
        [{"id": "a"}, {"id": "b"}],
    )


def test_json_metadata_and_kit_components_are_not_double_encoded():
    result = decode_records(
        [{"id": "kit", "kit_components": '{"a":2}', "metadata": '{"tags":["test"]}'}],
        [
            {"name": "id", "type": "character varying(50)"},
            {"name": "kit_components", "type": "jsonb"},
            {"name": "metadata", "type": "jsonb"},
        ],
    )
    assert result == [{"id": "kit", "kit_components": {"a": 2}, "metadata": {"tags": ["test"]}}]
