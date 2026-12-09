"""Handler для обработки списания из ФБС зоны"""

import json
import logging
from datetime import datetime, timezone, timedelta
from typing import List, Optional, Sequence

import asyncpg.exceptions
from app.core.kiz_errors import (
    KizGuardError,
    write_conflict_code,
    write_conflict_message,
)

from asyncpg import Connection, Pool

from app.core.schemas.write_off_fbs import WriteOffAccordingToFBS
from app.core.schemas.movement import MovementCreate
from app.core.enums import FbsShipmentSource, MovementType
from app.core.services.movement_service import MovementService
from app.core.exceptions import (
    AssemblyTasksAlreadyProcessedError,
    FbsShipmentItemsUpdateError,
    InconsistentFbsShipmentError,
    FbsKizProcessingError,
)
from app.core.services.fbs_kiz_shipment_service import FbsKizShipmentService
from app.core.services.fbs_input_validation import prepare_fbs_items
from app.infrastructure.database.repositories.fbs_kiz_repository import FbsKizRepository
from app.infrastructure.database.repositories.movement_repository import MovementRepository
from app.infrastructure.database.repositories.location_repository import LocationRepository
from app.infrastructure.database.repositories.fbs_shipment_repository import (
    FbsShipmentRepository,
    LOCK_ASSEMBLY_TASKS,
)
from app.shared.config import settings

logger = logging.getLogger(__name__)

# Экспоненциальный backoff для retry: базовый шаг 5 минут, максимум 30 минут
_RETRY_BASE_MINUTES = 5
_RETRY_MAX_MINUTES = 30

VALIDATE_ASSEMBLY_TASKS = LOCK_ASSEMBLY_TASKS


class AssemblyTaskValidationError(Exception):
    pass


def _calc_next_retry_at(retry_count: int) -> datetime:
    """Экспоненциальный backoff, максимум 30 минут."""
    minutes = min(_RETRY_BASE_MINUTES * (2**retry_count), _RETRY_MAX_MINUTES)
    return datetime.now(timezone.utc) + timedelta(minutes=minutes)


def format_fbs_processing_error(error: Exception) -> str:
    if isinstance(error, FbsKizProcessingError):
        return f"{error.error_code}: {error}"
    conflict_code = write_conflict_code(error)
    if conflict_code is not None:
        return f"{conflict_code}: {write_conflict_message(error)}"
    if isinstance(
        error,
        (
            asyncpg.exceptions.SerializationError,
            asyncpg.exceptions.DeadlockDetectedError,
        ),
    ):
        return f"CONCURRENT_WRITE_CONFLICT: {error}"
    return str(error)


async def validate_assembly_tasks(
    assembly_tasks: List[str],
    conn: Connection,
) -> None:
    """
    Блокирует зарегистрированные WMS задания и проверяет возможность списания.
    Подтверждение с movement identity сохраняется после создания движения.
    Бросает AssemblyTaskValidationError если:
    - часть task_id не существует в БД
    - часть task_id уже имеет is_shipped = TRUE
    """
    try:
        task_ids = [int(t) for t in assembly_tasks]
    except ValueError as e:
        raise ValueError(f"assembly_tasks содержит нечисловые значения: {e}")

    if len(task_ids) != len(set(task_ids)):
        raise AssemblyTaskValidationError("assembly_tasks содержит дубли")

    rows = await conn.fetch(VALIDATE_ASSEMBLY_TASKS, task_ids)

    found_ids = {row["task_id"] for row in rows}
    non_existing_ids = set(task_ids) - found_ids
    already_shipped = {row["task_id"] for row in rows if row["is_shipped"]}

    if non_existing_ids:
        logger.error(f"Сборочные задания не найдены в БД: {sorted(non_existing_ids)}")
        raise AssemblyTaskValidationError(f"Задания не найдены: {sorted(non_existing_ids)}")

    if already_shipped:
        logger.error(f"Сборочные задания уже отгружены: {sorted(already_shipped)}")
        raise AssemblyTasksAlreadyProcessedError(
            f"Задания уже отгружены: {sorted(already_shipped)}"
        )


async def _process_shipment_group_legacy(
    conn: Connection,
    product_id: str,
    total_quantity: int,
    all_assembly_tasks: List[str],
    author: str,
    movement_service: MovementService,
    shipment_repo: FbsShipmentRepository,
    item_ids: Sequence[int],
    retry_count: Optional[int] = None,
) -> int:
    """
    Выполняет списание для одной группы (по product_id).

    Должна вызываться внутри открытой транзакции — тогда при
    CheckViolationError откатываются и validate_assembly_tasks,
    и create_movement атомарно (is_shipped вернётся в false).

    Returns:
        movement_id созданного движения.

    Raises:
        asyncpg.exceptions.CheckViolationError: нехватка остатка.
        AssemblyTaskValidationError: задания не найдены или уже отгружены.
    """
    locked_items = await shipment_repo.lock_items_for_processing(conn, item_ids=item_ids)
    locked_item_ids = {row["item_id"] for row in locked_items}
    if locked_item_ids != set(item_ids):
        raise FbsShipmentItemsUpdateError(
            f"Не удалось заблокировать все FBS items: expected={sorted(item_ids)}, "
            f"locked={sorted(locked_item_ids)}"
        )
    shipment_ids = {row["shipment_id"] for row in locked_items}
    if len(shipment_ids) != 1:
        raise FbsShipmentItemsUpdateError(
            f"FBS items product group принадлежат разным shipments: {sorted(shipment_ids)}"
        )

    await shipment_repo.register_assembly_tasks(conn, item_ids=item_ids)
    try:
        await validate_assembly_tasks(all_assembly_tasks, conn)
    except AssemblyTasksAlreadyProcessedError as exc:
        linked_tasks = await shipment_repo.get_success_linked_assembly_tasks(
            conn, assembly_tasks=all_assembly_tasks
        )
        expected_tasks = {str(int(task_id)) for task_id in all_assembly_tasks}
        if not expected_tasks.issubset(linked_tasks):
            missing_links = sorted(expected_tasks - linked_tasks)
            raise InconsistentFbsShipmentError(
                "Обнаружено неконсистентное FBS-списание: сборочные задания "
                f"уже отгружены, но подтверждено не всё списание группы: {missing_links}"
            ) from exc
        raise

    movement = MovementCreate(
        movement_type=MovementType.SHIP,
        product_id=product_id,
        quantity=total_quantity,
        user_name=author,
        from_location_code=settings.FBS_LOCATION_CODE,
        reason=f"Списание из ФБС зоны. Сборочные задания: {all_assembly_tasks}",
    )
    created = await movement_service.create_movement_in_transaction(
        conn, [movement], auto_batches=True
    )
    movement_id = created[0].movement_id if len(created) == 1 else None
    unit_movements = [m for m in created for _ in range(m.quantity)]
    task_movement = dict(zip(all_assembly_tasks, unit_movements, strict=True))
    task_items = {
        task_id: row["item_id"]
        for row in locked_items
        for task_id in normalize_stored_assembly_tasks(row["assembly_tasks"])
    }
    claimed = await shipment_repo.mark_assembly_tasks_shipped(
        conn,
        results=[
            {
                "task_id": task_id,
                "movement_id": task_movement[task_id].movement_id,
                "movement_created_at": task_movement[task_id].created_at,
                "item_id": task_items[str(int(task_id))],
            }
            for task_id in all_assembly_tasks
        ],
    )
    if claimed != {str(int(task_id)) for task_id in all_assembly_tasks}:
        raise AssemblyTasksAlreadyProcessedError("Не удалось подтвердить все СЗ группы")
    updated_item_ids = set(
        await shipment_repo.mark_items_success_in_transaction(
            conn, item_ids=item_ids, movement_id=movement_id, retry_count=retry_count
        )
    )
    if updated_item_ids != set(item_ids):
        raise FbsShipmentItemsUpdateError(
            f"Не удалось обновить все FBS items: expected={sorted(item_ids)}, updated={sorted(updated_item_ids)}"
        )
    await shipment_repo.update_shipment_status(conn, shipment_ids.pop())
    return movement_id


def normalize_stored_assembly_tasks(value) -> list[str]:
    """Decode assembly_tasks read from jsonb and validate task identifiers."""
    if isinstance(value, str):
        value = json.loads(value)
    if not isinstance(value, (list, tuple)):
        raise ValueError("assembly_tasks должен быть JSON-массивом")
    result = []
    for task_id in value:
        result.append(str(int(task_id)))
    return result


async def _classify_task_occurrences(
    conn: Connection,
    *,
    product_id: str,
    locked_items: Sequence,
    shipment_repo: FbsShipmentRepository,
) -> tuple[list[dict], list[str]]:
    """Classify every payload occurrence while assembly-task rows are locked."""
    occurrences: list[dict] = []
    all_tasks: list[str] = []
    shipment_id = locked_items[0]["shipment_id"]

    for row in sorted(locked_items, key=lambda item: item["item_id"]):
        if row["product_id"] != product_id:
            raise FbsShipmentItemsUpdateError(
                f"Item {row['item_id']} имеет product_id={row['product_id']}, "
                f"ожидался {product_id}"
            )
        tasks = normalize_stored_assembly_tasks(row["assembly_tasks"])
        for occurrence_index, task_id in enumerate(tasks):
            occurrences.append(
                {
                    "shipment_id": shipment_id,
                    "item_id": row["item_id"],
                    "occurrence_index": occurrence_index,
                    "task_id": task_id,
                    "product_id": product_id,
                    "effect_quantity": 0,
                    "details": {},
                }
            )
            all_tasks.append(task_id)

    await shipment_repo.register_assembly_tasks(
        conn, item_ids=[row["item_id"] for row in locked_items]
    )
    states = await shipment_repo.lock_assembly_tasks(conn, assembly_tasks=all_tasks)
    confirmed_links = await shipment_repo.get_confirmed_task_links(
        conn, assembly_tasks=all_tasks, product_id=product_id
    )
    written_occurrences = await shipment_repo.get_written_task_occurrences(
        conn, item_ids=[row["item_id"] for row in locked_items]
    )
    input_errors = {}
    if hasattr(shipment_repo, "get_input_validation_errors"):
        input_errors = await shipment_repo.get_input_validation_errors(
            conn, item_ids=[row["item_id"] for row in locked_items]
        )

    owners: dict[str, dict] = {}
    new_tasks: list[str] = []
    for result in occurrences:
        task_id = result["task_id"]
        result["is_shipped_before"] = states.get(task_id)
        occurrence_key = (result["item_id"], result["occurrence_index"])
        if occurrence_key in written_occurrences:
            previous = written_occurrences[occurrence_key]
            owners.setdefault(task_id, result)
            result.update(
                outcome="written_off",
                effect_quantity=1,
                movement_id=previous["movement_id"],
                movement_created_at=previous["movement_created_at"],
                movement_ref=previous.get("movement_ref"),
                kiz_binding_id=previous.get("kiz_binding_id"),
                source_kind=previous.get("source_kind"),
                source_location_id=previous.get("source_location_id"),
                source_container_id=previous.get("source_container_id"),
                is_shipped_before=previous["is_shipped_before"],
                reason=previous["reason"],
                details={"preserved_from_previous_attempt": True},
            )
            continue
        if task_id in owners:
            owner = owners[task_id]
            result.update(
                outcome="duplicate_in_payload",
                reason="Повтор СЗ внутри текущей товарной группы; физический эффект учтён один раз",
                details={
                    "owner_item_id": owner["item_id"],
                    "owner_occurrence_index": owner["occurrence_index"],
                },
            )
            continue

        owners[task_id] = result
        if task_id not in states:
            result.update(
                outcome="inconsistent", reason="СЗ отсутствует в реестре WMS после регистрации"
            )
        elif not states[task_id]:
            error = input_errors.get(occurrence_key)
            if error is not None:
                result.update(
                    outcome="failed",
                    reason="Некорректная привязка СЗ во входном сообщении",
                    last_error=f"{error['code']}: {error['message']}",
                    details={"input_validation_error": error},
                )
            else:
                result.update(outcome="new", reason="Новое СЗ подготовлено к списанию")
                new_tasks.append(task_id)
        elif task_id in confirmed_links:
            link = confirmed_links[task_id]
            result.update(
                outcome="duplicate_skipped",
                reason="СЗ ранее подтверждённо списано; повторный эффект пропущен",
                existing_success_item_id=link["existing_success_item_id"],
                existing_movement_id=link["existing_movement_id"],
                existing_movement_created_at=link["existing_movement_created_at"],
                movement_ref=link.get("existing_movement_ref"),
                source_kind=link.get("source_kind"),
                source_location_id=link.get("source_location_id"),
                source_container_id=link.get("source_container_id"),
            )
        else:
            result.update(
                outcome="inconsistent",
                reason=(
                    "СЗ отмечено отгруженным, но подтверждённая связь с FBS movement не найдена"
                ),
            )

    return occurrences, new_tasks


def _item_task_state(results: Sequence[dict]) -> tuple[str, str, Optional[str]]:
    outcomes = {result["outcome"] for result in results}
    has_written = "written_off" in outcomes
    has_duplicate = bool(outcomes & {"duplicate_skipped", "duplicate_in_payload"})
    anomalies = outcomes & {"inconsistent", "not_found", "failed"}

    if "pending_retry" in outcomes:
        return "pending_retry", "pending_retry", "Новые СЗ ожидают повторного списания"
    if has_written and anomalies:
        return (
            "failed",
            "partially_completed",
            "Новые СЗ списаны, но часть СЗ требует сверки: " + ", ".join(sorted(anomalies)),
        )
    if has_written:
        resolution = "completed_with_duplicates" if has_duplicate else "completed"
        return "success", resolution, None
    if outcomes and outcomes <= {"duplicate_skipped", "duplicate_in_payload"}:
        return (
            "failed",
            "duplicate_only",
            "Нового списания нет: все СЗ являются подтверждёнными или внутривходными дублями",
        )
    return "failed", "failed", "СЗ не списаны: " + ", ".join(sorted(outcomes))


async def _save_task_level_item_states(
    conn: Connection,
    *,
    locked_items: Sequence,
    results: Sequence[dict],
    shipment_repo: FbsShipmentRepository,
    movement_id: Optional[int],
    retry_count: Optional[int],
    next_retry_at: Optional[datetime] = None,
    item_status_override: Optional[str] = None,
    multi_source: bool = False,
) -> None:
    by_item: dict[int, list[dict]] = {}
    for result in results:
        by_item.setdefault(result["item_id"], []).append(result)

    for row in locked_items:
        item_results = by_item.get(row["item_id"], [])
        status, resolution, error = _item_task_state(item_results)
        if any(result.get("details", {}).get("retry_exhausted") for result in item_results):
            status = "retry_exhausted"
        if item_status_override is not None:
            status = item_status_override
        # Preserve the legacy contract: movement_id is exposed only by a
        # successful item. Partial physical effects remain fully linked in the
        # task-result rows through (movement_id, movement_created_at).
        item_movement_id = None
        if status == "success":
            item_movement_id = movement_id
            if item_movement_id is None and not multi_source:
                written_results = [
                    result
                    for result in item_results
                    if result["outcome"] == "written_off" and result.get("movement_id")
                ]
                if written_results:
                    coordinates = {
                        (result["movement_id"], result.get("movement_created_at"))
                        for result in written_results
                    }
                    if len(coordinates) == 1:
                        item_movement_id = written_results[0]["movement_id"]
        updated = await shipment_repo.update_item_task_result(
            conn,
            item_id=row["item_id"],
            status=status,
            task_resolution_status=resolution,
            error_message=error,
            movement_id=item_movement_id,
            retry_count=retry_count,
            next_retry_at=next_retry_at if status == "pending_retry" else None,
        )
        if not updated:
            raise FbsShipmentItemsUpdateError(
                f"Не удалось обновить task-level итог item_id={row['item_id']}"
            )


async def _process_shipment_group_task_level(
    conn: Connection,
    *,
    product_id: str,
    total_quantity: int,
    author: str,
    movement_service: MovementService,
    shipment_repo: FbsShipmentRepository,
    item_ids: Sequence[int],
    retry_count: Optional[int],
    expected_statuses: Optional[set[str]],
    binding_errors: Optional[dict[str, FbsKizProcessingError]] = None,
    has_payload_kiz_bindings: bool = False,
) -> Optional[int]:
    locked_items = await shipment_repo.lock_items_for_processing(conn, item_ids=item_ids)
    if {row["item_id"] for row in locked_items} != set(item_ids):
        raise FbsShipmentItemsUpdateError(
            f"Не удалось заблокировать все FBS items: expected={sorted(item_ids)}"
        )
    shipment_ids = {row["shipment_id"] for row in locked_items}
    if len(shipment_ids) != 1:
        raise FbsShipmentItemsUpdateError("FBS items принадлежат разным shipments")
    if expected_statuses is not None and any(
        row["status"] not in expected_statuses for row in locked_items
    ):
        logger.info(
            "Task-level FBS attempt skipped after row lock: item status changed | "
            "item_ids=%s | expected_statuses=%s | actual_statuses=%s",
            sorted(item_ids),
            sorted(expected_statuses),
            sorted({row["status"] for row in locked_items}),
        )
        movement_ids = {row["movement_id"] for row in locked_items if row["movement_id"]}
        return movement_ids.pop() if len(movement_ids) == 1 else None

    results, new_tasks = await _classify_task_occurrences(
        conn,
        product_id=product_id,
        locked_items=locked_items,
        shipment_repo=shipment_repo,
    )
    all_result_tasks = [result["task_id"] for result in results]
    if hasattr(shipment_repo, "has_kiz_bindings") and await shipment_repo.has_kiz_bindings(
        conn, assembly_tasks=all_result_tasks
    ):
        occurrence_bindings = await FbsKizRepository().lock_bindings(conn, all_result_tasks)
        for result in results:
            binding = occurrence_bindings.get(result["task_id"])
            if binding is not None:
                result["kiz_binding_id"] = binding["binding_id"]
    movement_id: Optional[int] = None
    movement_created_at: Optional[datetime] = None
    movements: list[dict] = []
    has_persisted_bindings = False
    if new_tasks and hasattr(shipment_repo, "has_kiz_bindings"):
        has_persisted_bindings = await shipment_repo.has_kiz_bindings(
            conn, assembly_tasks=new_tasks
        )
    if new_tasks and (has_payload_kiz_bindings or has_persisted_bindings or binding_errors):
        movements = await FbsKizShipmentService(FbsKizRepository()).process(
            conn,
            shipment_id=next(iter(shipment_ids)),
            product_id=product_id,
            author=author,
            fbs_location_code=settings.FBS_LOCATION_CODE,
            results=results,
            new_tasks=new_tasks,
            binding_errors=binding_errors,
        )
        if len(movements) == 1:
            movement_id = movements[0]["movement_id"]
            movement_created_at = movements[0]["created_at"]
    elif new_tasks:
        movement = MovementCreate(
            movement_type=MovementType.SHIP,
            product_id=product_id,
            quantity=len(new_tasks),
            user_name=author,
            from_location_code=settings.FBS_LOCATION_CODE,
            reason=f"Списание из ФБС зоны. Новые сборочные задания: {new_tasks}",
        )
        created = await movement_service.create_movement_in_transaction(
            conn, [movement], auto_batches=True
        )
        movement_id = created[0].movement_id if len(created) == 1 else None
        movement_created_at = created[0].created_at if len(created) == 1 else None
        unit_movements = []
        for m in created:
            movement_ref = (
                await shipment_repo.get_movement_ref(
                    conn, movement_id=m.movement_id, movement_created_at=m.created_at
                )
                if hasattr(shipment_repo, "get_movement_ref")
                else None
            )
            unit_movements.extend((m, movement_ref) for _ in range(m.quantity))
        pending_results = [r for r in results if r["outcome"] == "new"]
        for result, (actual, movement_ref) in zip(pending_results, unit_movements, strict=True):
            result.update(
                outcome="written_off",
                effect_quantity=1,
                movement_id=actual.movement_id,
                movement_created_at=actual.created_at,
                movement_ref=movement_ref,
                source_kind="fbs_zone",
                source_location_id=getattr(actual, "from_location_id", None),
                source_container_id=None,
                reason="СЗ списано текущим movement",
            )

    written_tasks = {
        result["task_id"]
        for result in results
        if result["outcome"] == "written_off"
        and not result["details"].get("preserved_from_previous_attempt")
    }
    claimed = (
        await shipment_repo.mark_assembly_tasks_shipped(
            conn,
            results=[
                result
                for result in results
                if result["outcome"] == "written_off"
                and not result["details"].get("preserved_from_previous_attempt")
            ],
        )
        if written_tasks
        else set()
    )
    if claimed != written_tasks:
        raise AssemblyTasksAlreadyProcessedError(
            f"Не удалось атомарно захватить новые СЗ: expected={sorted(written_tasks)}, "
            f"updated={sorted(claimed)}"
        )

    # Per-unit retryable failures no longer raise out of the physical transaction.
    # Keep the existing bounded retry contract also for these local failures.
    limits = {row["item_id"]: row["max_retries"] for row in locked_items}
    if retry_count is not None:
        for result in results:
            if result["outcome"] == "pending_retry" and retry_count >= limits[result["item_id"]]:
                result.update(outcome="failed", reason="Исчерпаны попытки списания СЗ")
                result["details"]["retry_exhausted"] = True

    await shipment_repo.upsert_task_results(conn, results=results)
    await _save_task_level_item_states(
        conn,
        locked_items=locked_items,
        results=results,
        shipment_repo=shipment_repo,
        movement_id=movement_id,
        retry_count=retry_count,
        next_retry_at=(
            _calc_next_retry_at(retry_count or 0)
            if any(result["outcome"] == "pending_retry" for result in results)
            else None
        ),
        multi_source=len(movements) > 1,
    )
    shipment_id = shipment_ids.pop()
    await shipment_repo.update_shipment_status(conn, shipment_id)
    logger.info(
        "Task-level FBS group processed | shipment_id=%s | product_id=%s | "
        "incoming_tasks=%s | new_tasks=%s | duplicate_tasks=%s | "
        "inconsistent_tasks=%s | not_found_tasks=%s | movement_id=%s | "
        "declared_quantity=%s",
        shipment_id,
        product_id,
        len(results),
        len(new_tasks),
        sum(r["outcome"] in {"duplicate_skipped", "duplicate_in_payload"} for r in results),
        sum(r["outcome"] == "inconsistent" for r in results),
        sum(r["outcome"] == "not_found" for r in results),
        movement_id,
        total_quantity,
    )
    return movement_id


async def _process_shipment_group(
    conn: Connection,
    product_id: str,
    total_quantity: int,
    all_assembly_tasks: List[str],
    author: str,
    movement_service: MovementService,
    shipment_repo: FbsShipmentRepository,
    item_ids: Sequence[int],
    retry_count: Optional[int] = None,
    expected_statuses: Optional[set[str]] = None,
    binding_errors: Optional[dict[str, FbsKizProcessingError]] = None,
    has_payload_kiz_bindings: bool = False,
) -> Optional[int]:
    if settings.FBS_TASK_PROCESSING_MODE == "task_level":
        return await _process_shipment_group_task_level(
            conn,
            product_id=product_id,
            total_quantity=total_quantity,
            author=author,
            movement_service=movement_service,
            shipment_repo=shipment_repo,
            item_ids=item_ids,
            retry_count=retry_count,
            expected_statuses=expected_statuses,
            binding_errors=binding_errors,
            has_payload_kiz_bindings=has_payload_kiz_bindings,
        )
    return await _process_shipment_group_legacy(
        conn=conn,
        product_id=product_id,
        total_quantity=total_quantity,
        all_assembly_tasks=all_assembly_tasks,
        author=author,
        movement_service=movement_service,
        shipment_repo=shipment_repo,
        item_ids=item_ids,
        retry_count=retry_count,
    )


async def record_task_level_attempt_failure(
    conn: Connection,
    *,
    product_id: str,
    item_ids: Sequence[int],
    shipment_repo: FbsShipmentRepository,
    outcome: str,
    error_message: str,
    retry_count: Optional[int] = None,
    next_retry_at: Optional[datetime] = None,
    item_status_override: Optional[str] = None,
) -> None:
    """Persist a rolled-back task-level attempt in a fresh short transaction."""
    if outcome not in {"pending_retry", "failed"}:
        raise ValueError(f"Недопустимый outcome ошибки: {outcome}")
    locked_items = await shipment_repo.lock_items_for_processing(conn, item_ids=item_ids)
    if {row["item_id"] for row in locked_items} != set(item_ids):
        raise FbsShipmentItemsUpdateError("Не удалось заблокировать items для записи ошибки")
    results, _ = await _classify_task_occurrences(
        conn,
        product_id=product_id,
        locked_items=locked_items,
        shipment_repo=shipment_repo,
    )
    result_tasks = [result["task_id"] for result in results]
    bindings = {}
    if hasattr(shipment_repo, "has_kiz_bindings") and await shipment_repo.has_kiz_bindings(
        conn, assembly_tasks=result_tasks
    ):
        bindings = await FbsKizRepository().lock_bindings(conn, result_tasks)
    for result in results:
        binding = bindings.get(result["task_id"])
        if binding is not None:
            result["kiz_binding_id"] = binding["binding_id"]
        if result["outcome"] == "new":
            result.update(
                outcome=outcome,
                reason=(
                    "Списание отложено до retry"
                    if outcome == "pending_retry"
                    else "Списание завершилось ошибкой"
                ),
                last_error=error_message,
            )
    await shipment_repo.upsert_task_results(conn, results=results)
    await _save_task_level_item_states(
        conn,
        locked_items=locked_items,
        results=results,
        shipment_repo=shipment_repo,
        movement_id=None,
        retry_count=retry_count,
        next_retry_at=next_retry_at,
        item_status_override=item_status_override,
    )
    await shipment_repo.update_shipment_status(conn, locked_items[0]["shipment_id"])


def _group_items(
    items: List[WriteOffAccordingToFBS],
) -> List[WriteOffAccordingToFBS]:
    """
    Группирует items по product_id: суммирует quantity, объединяет assembly_tasks.
    Author берётся от первого встреченного объекта с данным product_id.
    """
    grouped: dict[str, WriteOffAccordingToFBS] = {}
    for item in items:
        if item.product_id not in grouped:
            grouped[item.product_id] = item.model_copy(deep=True)
        else:
            acc = grouped[item.product_id]
            grouped[item.product_id] = acc.model_copy(
                update={
                    "quantity": acc.quantity + item.quantity,
                    "assembly_tasks": acc.assembly_tasks + item.assembly_tasks,
                    "kiz_bindings": (acc.kiz_bindings or []) + (item.kiz_bindings or []),
                }
            )
    return list(grouped.values())


def _items_to_dicts(items: List[WriteOffAccordingToFBS]) -> List[dict]:
    """Конвертирует список схем в список dict для репозитория."""
    return [item.model_dump() for item in items]


async def handle_write_off_fbs(
    items: List[WriteOffAccordingToFBS],
    pool: Pool,
    raw_message: Optional[dict] = None,
    shipment_id: Optional[int] = None,
    source: FbsShipmentSource = FbsShipmentSource.STANDARD,
) -> int:
    """
    Обрабатывает список объектов списания из ФБС зоны.

    Если shipment_id передан (consumer уже создал запись до валидации) —
    использует его. Иначе создаёт shipment сам (для прямых вызовов).

    Шаги:
    1. Создать fbs_shipment_items для уже существующего shipment
    2. Для каждой группы product_id — попытка списания (отдельная транзакция):
       - Успех          → status=success, movement_id заполнен
       - CheckViolation → status=pending_retry, next_retry_at заполнен
       - Другая ошибка  → status=failed, error_message заполнен
    3. Пересчитать статус shipment

    Returns:
        shipment_id
    """
    shipment_repo = FbsShipmentRepository()
    movement_repo = MovementRepository(pool)
    location_repo = LocationRepository(pool)
    movement_service = MovementService(movement_repo, location_repo)
    fbs_kiz_repo = FbsKizRepository()

    if settings.FBS_TASK_PROCESSING_MODE == "task_level":
        items = prepare_fbs_items(items)

    grouped_items = _group_items(items)

    if len(grouped_items) < len(items):
        logger.info(
            f"Группировка: {len(items)} позиций → {len(grouped_items)} уникальных product_id"
        )

    # --- Создаём shipment_items (shipment уже создан consumer'ом ДО валидации) ---
    async with pool.acquire() as conn:
        async with conn.transaction():
            if shipment_id is None:
                # Прямой вызов без consumer'а — создаём shipment здесь
                shipment_id = await shipment_repo.create_shipment(
                    conn,
                    raw_message=raw_message if raw_message is not None else [],
                    total_items=len(items),
                    source=source.value,
                )
            item_ids = await shipment_repo.create_shipment_items(
                conn,
                shipment_id=shipment_id,
                items=_items_to_dicts(items),
            )
            binding_errors = await fbs_kiz_repo.persist_bindings(
                conn,
                shipment_id=shipment_id,
                item_bindings=[
                    (item_id, item.product_id, item.kiz_bindings or [])
                    for item, item_id in zip(items, item_ids)
                ],
            )
            if settings.FBS_TASK_PROCESSING_MODE == "task_level":
                # Persist errors before the physical attempt, so a failed movement
                # or a later item/worker retry cannot turn a blocked KIZ into an
                # ordinary unmarked unit. Corrected messages create new items.
                input_results = []
                for item, item_id in zip(items, item_ids):
                    for index, task_id in enumerate(item.assembly_tasks):
                        error = item._task_input_errors.get(task_id)
                        if task_id in binding_errors:
                            exc = binding_errors[task_id]
                            error = {"code": exc.error_code, "message": str(exc)}
                        if error is not None:
                            input_results.append(
                                {
                                    "shipment_id": shipment_id,
                                    "item_id": item_id,
                                    "occurrence_index": index,
                                    "task_id": task_id,
                                    "product_id": item.product_id,
                                    "outcome": "failed",
                                    "effect_quantity": 0,
                                    "reason": "Некорректная привязка СЗ во входном сообщении",
                                    "last_error": f"{error['code']}: {error['message']}",
                                    "details": {"input_validation_error": error},
                                }
                            )
                if input_results:
                    await shipment_repo.upsert_task_results(conn, results=input_results)

    logger.info(f"Shipment items созданы | shipment_id={shipment_id} | items={len(item_ids)}")

    # Маппинг product_id → list[item_id] для обновления статусов
    product_to_item_ids: dict[str, List[int]] = {}
    for item, item_id in zip(items, item_ids):
        product_to_item_ids.setdefault(item.product_id, []).append(item_id)

    # --- Транзакции 2..N: списание каждой группы ---
    for group in grouped_items:
        related_item_ids = product_to_item_ids.get(group.product_id, [])
        try:
            async with pool.acquire() as conn:
                async with conn.transaction():
                    # validate_assembly_tasks + create_movement — одна транзакция.
                    # CheckViolationError откатит оба, is_shipped вернётся в false.
                    movement_id = await _process_shipment_group(
                        conn=conn,
                        product_id=group.product_id,
                        total_quantity=group.quantity,
                        all_assembly_tasks=group.assembly_tasks,
                        author=group.author,
                        movement_service=movement_service,
                        shipment_repo=shipment_repo,
                        item_ids=related_item_ids,
                        binding_errors={
                            task_id: error
                            for task_id, error in binding_errors.items()
                            if task_id in set(group.assembly_tasks)
                        },
                        has_payload_kiz_bindings=bool(group.kiz_bindings),
                    )

            logger.info(
                f"Списание выполнено | product_id={group.product_id} | "
                f"qty={group.quantity} | movement_id={movement_id}"
            )

        except KizGuardError as e:
            async with pool.acquire() as conn:
                async with conn.transaction():
                    await shipment_repo.record_write_conflict(
                        conn,
                        related_item_ids,
                        write_conflict_code(e),
                        write_conflict_message(e),
                        0,
                        _calc_next_retry_at(0),
                    )
                    await shipment_repo.update_shipment_status(conn, shipment_id)

        except (
            asyncpg.exceptions.CheckViolationError,
            asyncpg.exceptions.SerializationError,
            asyncpg.exceptions.DeadlockDetectedError,
            FbsKizProcessingError,
        ) as e:
            if isinstance(e, FbsKizProcessingError) and not e.retryable:
                logger.error(
                    "Permanent FBS KIZ error | product_id=%s | code=%s | error=%s",
                    group.product_id,
                    e.error_code,
                    e,
                )
                async with pool.acquire() as conn:
                    async with conn.transaction():
                        await record_task_level_attempt_failure(
                            conn,
                            product_id=group.product_id,
                            item_ids=related_item_ids,
                            shipment_repo=shipment_repo,
                            outcome="failed",
                            error_message=f"{e.error_code}: {e}",
                        )
                continue
            retry_count = 0  # первая попытка
            next_retry_at = _calc_next_retry_at(retry_count)
            error_message = format_fbs_processing_error(e)
            logger.warning(
                f"Retryable FBS error | product_id={group.product_id} | "
                f"next_retry_at={next_retry_at.isoformat()} | error={error_message}"
            )
            async with pool.acquire() as conn:
                if settings.FBS_TASK_PROCESSING_MODE == "task_level":
                    async with conn.transaction():
                        await record_task_level_attempt_failure(
                            conn,
                            product_id=group.product_id,
                            item_ids=related_item_ids,
                            shipment_repo=shipment_repo,
                            outcome="pending_retry",
                            error_message=error_message,
                            retry_count=retry_count,
                            next_retry_at=next_retry_at,
                        )
                else:
                    for item_id in related_item_ids:
                        await shipment_repo.update_item_status(
                            conn,
                            item_id=item_id,
                            status="pending_retry",
                            error_message=error_message,
                            retry_count=retry_count,
                            next_retry_at=next_retry_at,
                        )

        except Exception as e:
            logger.error(
                f"Ошибка списания | product_id={group.product_id} | error={e}",
                exc_info=True,
            )
            async with pool.acquire() as conn:
                if settings.FBS_TASK_PROCESSING_MODE == "task_level":
                    async with conn.transaction():
                        await record_task_level_attempt_failure(
                            conn,
                            product_id=group.product_id,
                            item_ids=related_item_ids,
                            shipment_repo=shipment_repo,
                            outcome="failed",
                            error_message=str(e),
                        )
                else:
                    for item_id in related_item_ids:
                        await shipment_repo.update_item_status(
                            conn,
                            item_id=item_id,
                            status="failed",
                            error_message=str(e),
                        )

    # --- Итог: пересчитать статус shipment ---
    async with pool.acquire() as conn:
        await shipment_repo.update_shipment_status(conn, shipment_id)

    logger.info(f"Обработка завершена | shipment_id={shipment_id}")
    return shipment_id
