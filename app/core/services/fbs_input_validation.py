"""Split identifiable binding errors from the unchanged FBS position contract."""

from collections import defaultdict

from pydantic import ValidationError

from app.core.schemas.write_off_fbs import KizBinding, WriteOffAccordingToFBS


def prepare_fbs_items(items: list[WriteOffAccordingToFBS]) -> list[WriteOffAccordingToFBS]:
    """Block every participant of an ambiguous binding, across the whole message.

    No canonical binding is chosen for a conflict. Evidence lives on each affected
    occurrence, including an unmarked occurrence of the same task in another item.
    """
    items = [item.model_copy(deep=True) for item in items]
    by_task = defaultdict(list)
    by_code = defaultdict(list)
    errors = {}
    for item in items:
        errors.update(item._task_input_errors)
        for binding in item.kiz_bindings or []:
            by_task[binding.assembly_task].append((item.product_id, binding.kiz_code))
            by_code[binding.kiz_code].append(binding.assembly_task)
    for task, bindings in by_task.items():
        if len(set(bindings)) > 1:
            errors[task] = {
                "code": "ASSEMBLY_TASK_BINDING_CONFLICT",
                "message": "СЗ имеет несколько разных привязок КИЗ/товара во входном сообщении",
            }
    for code, tasks in by_code.items():
        if len(set(tasks)) > 1:
            for task in tasks:
                errors[task] = {
                    "code": "KIZ_BINDING_CONFLICT",
                    "message": f"КИЗ '{code}' указан у нескольких СЗ: {', '.join(sorted(set(tasks), key=int))}",
                }
    for item in items:
        item._task_input_errors = {
            task: errors[task] for task in item.assembly_tasks if task in errors
        }
        item.kiz_bindings = [
            binding for binding in item.kiz_bindings or [] if binding.assembly_task not in errors
        ] or None
    return items


def parse_fbs_items(raw: object, *, partial: bool) -> list[WriteOffAccordingToFBS]:
    """Structural errors still reject the message; unit errors require a known SZ."""
    if not isinstance(raw, list) or not raw or not all(isinstance(row, dict) for row in raw):
        raise ValueError("raw_message должен быть непустым JSON array объектов")
    if not partial:
        return [WriteOffAccordingToFBS(**row) for row in raw]
    items = []
    for row in raw:
        # Validate product, quantity, bigint task IDs etc. before considering bindings.
        item = WriteOffAccordingToFBS(**(row | {"kiz_bindings": None}))
        item.assembly_tasks = [str(int(task)) for task in item.assembly_tasks]
        if len(set(item.assembly_tasks)) != len(item.assembly_tasks):
            raise ValueError("assembly_tasks содержит дубли после нормализации")
        raw_bindings = row.get("kiz_bindings")
        if raw_bindings is None:
            items.append(item)
            continue
        if not isinstance(raw_bindings, list):
            raise ValueError("kiz_bindings должен быть массивом")
        bindings = []
        for value in raw_bindings:
            # An unknown/missing task cannot be safely assigned to any occurrence.
            if not isinstance(value, dict):
                raise ValueError("kiz_bindings elements must be objects")
            try:
                identifier = value["assembly_task"]
                if isinstance(identifier, bool) or not isinstance(identifier, (str, int)):
                    raise ValueError("invalid task identifier")
                task = str(int(identifier))
            except (KeyError, ValueError, TypeError) as exc:
                raise ValueError("kiz_bindings должен содержать идентифицируемое СЗ") from exc
            if task not in item.assembly_tasks:
                raise ValueError("kiz_bindings содержит СЗ вне assembly_tasks: " + task)
            try:
                binding = KizBinding.model_validate(value | {"assembly_task": task})
            except ValidationError as exc:
                item._task_input_errors[task] = {
                    "code": "INVALID_KIZ_BINDING",
                    "message": str(exc),
                }
                continue
            bindings.append(binding)
        item.kiz_bindings = bindings or None
        items.append(item)
    return prepare_fbs_items(items)
