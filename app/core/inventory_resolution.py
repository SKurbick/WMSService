"""Operator guidance; instructions never grant permission or claim a physical effect."""

INVENTORY_BASE = "/api/inventory-documents/{document_id}"


def operator_guidance(conflicts):
    issues = []
    for item in conflicts:
        reason = item["reason"]
        status = "recount_required"
        operations = [
            "POST " + INVENTORY_BASE + "/identity-counts",
            "POST " + INVENTORY_BASE + "/identity-counts/{count_id}/scans",
            "POST " + INVENTORY_BASE + "/identity-counts/{count_id}/complete",
        ]
        steps = ["Сохранить ошибочную попытку и выполнить новый фактический пересчёт."]
        new_window = False
        if reason == "missing_kiz" and "container_id" in item and item["container_id"] is None:
            status = "manual_resolution_available"
            operations = ["GET /api/kiz/{kiz_code}", "POST /api/kiz/{kiz_code}/deactivate"]
            steps = [
                "После расследования подтвердить именно потерю active loose КИЗ; деактивация требует причины и не списывает товар.",
                "Освободить freeze, выполнить допустимое lifecycle-решение, подтвердить новое окно и пересчитать КИЗ и unidentified loose; shortage применяется только согласованием документа.",
            ]
            new_window = True
        elif reason == "unknown_kiz":
            status = "manual_resolution_available"
            operations = ["GET /api/kiz/{kiz_code}", "POST /api/kiz/assign"]
            steps = [
                "Установить SKU и реальное место найденной единицы. Assignment допустим лишь для неизвестного кода и существующей eligible unidentified единицы; он не создаёт товар."
            ]
            new_window = True
        elif (
            reason == "kiz_lifecycle_requires_explicit_resolution"
            and item.get("status") == "registered"
        ):
            status = "manual_resolution_available"
            operations = ["GET /api/kiz/{kiz_code}", "POST /api/kiz/activate"]
            steps = [
                "Registered без holder не имеет физического адреса. После проверки фактической единицы выполнить explicit activation только при наличии eligible capacity."
            ]
            new_window = True
        elif reason in (
            "kiz_outside_scope_or_sku",
            "holder_change_requires_resolution",
            "identity_exchange_requires_resolution",
            "source_outside_frozen_scope",
        ):
            status = "manual_resolution_available"
            operations = [
                "GET /api/kiz/{kiz_code}",
                "POST /api/kiz-operations/transfer",
                "POST /api/container-operations/extract",
                "POST /api/container-operations/fill",
            ]
            steps = [
                "Проверить настоящий holder/SKU/область. Использовать только соответствующую реальному перемещению controlled операцию; обмен holder при неизменном quantity может потребовать extract/fill с explicit КИЗ.",
                "Область запущенного документа не расширяется; при необходимости создать новый документ.",
            ]
            new_window = True
        elif reason == "container_unknown_or_outside_scope":
            status = "manual_resolution_available"
            operations = [
                "GET /api/containers/{qr_code}",
                "POST /api/containers/register",
                "POST /api/container-operations/move",
                "POST /api/container-operations/fill",
            ]
            steps = [
                "Проверить, существует ли QR в другом адресе. Реальную смену места оформить controlled move.",
                "Неизвестный QR можно зарегистрировать только пустым; fill использует существующий eligible stock. Не придумывать приход или количество для заполнения.",
            ]
            new_window = True
        elif (
            reason
            in (
                "missing_container",
                "blocked_container",
                "kiz_lifecycle_requires_explicit_resolution",
            )
            or reason == "missing_kiz"
        ):
            status = "manual_escalation_required"
            operations = [
                "GET /api/kiz/{kiz_code}",
                "GET /api/containers/{qr_code}",
                "POST " + INVENTORY_BASE + "/freeze/release",
                "POST " + INVENTORY_BASE + "/close-without-adjustment",
            ]
            steps = [
                "Штатного безопасного автоматического исправления этого состояния нет. Нужны расследование и отдельное разрешённое domain-решение.",
                "Не удалять потерянный QR, не перемещать фиктивный контейнер, не активировать shipped/terminal КИЗ и не заменять identity quantity-adjust.",
                "Допустимо явно release и закрыть без применения; расхождение и история остаются неразрешёнными.",
            ]
            new_window = True
        if new_window and status == "manual_resolution_available":
            operations = [
                "POST " + INVENTORY_BASE + "/return-to-count",
                "POST " + INVENTORY_BASE + "/freeze/release",
            ] + operations
            steps.append(
                "До внешних операций вернуть pending документ на count и явно release freeze; после решения нужен новый freeze confirmation и все финальные counts. Если условия API не выполнены — передать случай на ручную эскалацию."
            )
        issues.append(
            dict(
                **item,
                resolution_state=status,
                allowed_operations=operations,
                instructions=steps,
                requires_new_freeze_confirmation=new_window,
                requires_final_recount=True,
            )
        )
    escalation = any(i["resolution_state"] == "manual_escalation_required" for i in issues)
    return dict(
        state="manual_escalation_required"
        if escalation
        else "resolution_required"
        if issues
        else "no_unresolved_conflicts",
        manual_escalation_required=escalation,
        requires_final_recount=bool(issues),
        issues=issues,
        resume_operations=(
            [
                "POST " + INVENTORY_BASE + "/freeze",
                "POST " + INVENTORY_BASE + "/freeze/confirm",
                "POST " + INVENTORY_BASE + "/identity-counts",
                "POST " + INVENTORY_BASE + "/items/{item_id}/attempts",
                "POST " + INVENTORY_BASE + "/submit",
            ]
            if issues
            else []
        ),
    )


def with_guidance(plan):
    plan = dict(plan)
    guidance = operator_guidance(plan["conflicts"])
    plan["operator_guidance"] = guidance
    plan["resolution"] = list(
        dict.fromkeys(step for issue in guidance["issues"] for step in issue["instructions"])
    )
    return plan
