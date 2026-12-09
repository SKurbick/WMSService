# Kit Operations

Статус: `CURRENT`.

## Расход партий после migration 20261209

Существующий POST расширен необязательными полями. Прежний запрос без них
по-прежнему расходует только доступную россыпь без партии на точном адресе.

```json
{
  "operation_type": "assembly",
  "kit_product_id": "metawild_test",
  "quantity": "3.00",
  "author": "operator",
  "location_code": "PUSHKINO-КОМПЛЕКТАЦИЯ",
  "stock_selection": "auto",
  "source_batches": {"component_sku": "document-guid"}
}
```

`stock_selection`: `unbatched` (default) либо `auto`. В auto допускается несколько
партий; сначала расходуется допустимый остаток без партии. Точный GUID в
`source_batches` имеет приоритет и запрещает fallback. При assembly ключи — SKU
компонентов, при disassembly — SKU комплекта. Неизвестный/нерасходуемый SKU — 400.
Поле source_batches необязательно; пустой object не ограничивает auto.
КИЗ-защита и ограничения direct/loose сохраняются. Недостаток — 409 без изменений.

Результат сборки/разборки всегда без партии. Детали GET содержат фактические
исходные партии и актуальные document_number; при нескольких партиях компонента
есть несколько consumption items, каждый со своим movement и total_quantity.
Количество результата и header quantity не меняют смысла.

Для пересортицы существующий POST также принимает `stock_selection` и точный
`batch_number`. В отличие от kit результата, каждая партия переносится на новый
SKU с сохранением количества. GET содержит пары outgoing/incoming по партиям.
Старый запрос и прежде существующие поля сохраняются.

## Назначение

Kit operations добавляют MVP комплектации и разукомплектации комплектов/metawild внутри WMS Service. 1С из этого flow не вызывается, RabbitMQ не используется, внешняя синхронизация не выполняется.

Поддерживаемые операции:

- `assembly` - собрать готовый комплект из компонентов;
- `disassembly` - разобрать готовый комплект обратно на компоненты.

Retry/idempotency key не реализован. Повторный одинаковый `POST /api/kit-operations` считается новой операцией, если валидация и остатки позволяют ее выполнить.

## Разрешённые локации

Комплектация/разукомплектация выполняется только на активных WMS-локациях, которые разрешены через `wms.operation_locations`:

- `operation_code = 'kit_operations'`;
- `scope = 'direct'`;
- `is_active = true`.

Разрешённых локаций может быть несколько. `POST /api/kit-operations` по-прежнему требует `location_code`, но перед выполнением операции проверяет, что этот код есть в `wms.locations`, локация активна и для неё есть активная строка в `wms.operation_locations`.

`scope='direct'` означает: используются только остатки непосредственно на `operation_locations.location_id`. Дочерние адреса и subtree не учитываются.

Проверка `level=5` для kit operations отсутствует: разрешённой может быть зона или адрес другого уровня.

В БД для `wms.operation_locations` нужен unique index `uq_operation_locations_operation_location_scope` на `(operation_code, location_id, scope)`.

## Источник состава

Состав комплекта читается из `public.products.kit_components` по `products.id = kit_product_id`.

Комплект валиден, если:

- `is_active = true`;
- `is_kit = true`;
- `kit_components IS NOT NULL`;
- `kit_components` является непустым объектом `{component_product_id: quantity_per_kit}`.

Каждый component product должен существовать в `public.products`, быть активным, а `quantity_per_kit` должен быть больше 0.

## Assembly Flow

`POST /api/kit-operations` с `operation_type = assembly`:

- проверяет активную локацию по `location_code`;
- проверяет активное разрешение `wms.operation_locations` для `kit_operations/direct`;
- берет advisory lock по `kit_product_id + location_id`;
- блокирует расходную россыпь компонентов через `SELECT ... FOR UPDATE`;
- создает `wms.kit_operations` со статусом `processing`, включая `operation_location_id`, `location_id`, `location_code`;
- для каждого компонента создает item `component_consumption` и movement `kit_assembly` с `from_location_id`;
- создает item `kit_result` и movement `kit_assembly` с `to_location_id`;
- обновляет operation до `completed`.

Роли строк при сборке:

- `component_consumption` - списание компонента;
- `kit_result` - приход готового комплекта.

## Disassembly Flow

`operation_type = disassembly`:

- блокирует расходную россыпь самого комплекта на выбранной direct-локации;
- создает item `kit_consumption` и movement `kit_disassembly` с `from_location_id`;
- для каждого компонента создает item `component_result` и movement `kit_disassembly` с `to_location_id`.

Роли строк при разукомплектации:

- `kit_consumption` - списание готового комплекта;
- `component_result` - приход компонентов.

## MVP Ограничения

Расходный остаток поддерживается только как россыпь на выбранной direct-локации:

- `wms.inventory.location_id = operation_locations.location_id`;
- `wms.inventory.status = 'available'`;
- `batch_number IS NULL`;
- `container_code IS NULL`.

Если нужный расходный остаток есть только в контейнере, endpoint возвращает HTTP 409:
в MVP kit operation поддерживает только россыпной остаток.

Не реализовано в MVP:

- subtree mode;
- расход container stock;
- расход batch stock;
- retry/idempotency key;
- синхронизация с 1С или другой внешней системой.

## API

- `GET /api/kit-operations/locations` - список разрешённых локаций.
- `POST /api/kit-operations/locations` - добавить или реактивировать разрешённую direct-локацию.
- `PATCH /api/kit-operations/locations/{operation_location_id}/deactivate` - деактивировать разрешённую локацию.
- `POST /api/kit-operations` - выполнить `assembly` или `disassembly`.
- `GET /api/kit-operations` - журнал операций с фильтрами.
- `GET /api/kit-operations/{operation_id}` - детальная карточка операции со строками и movement-связями.

## Movements

Все движения создаются только через `INSERT INTO wms.movements`; `wms.inventory` напрямую не меняется.

Общие поля:

- `source_type = kit_operation`;
- `source_id = operation_id`;
- `source_item_id = item_id`;
- `metadata.role` - роль строки;
- `metadata.operation_type` - `assembly` или `disassembly`;
- `metadata.kit_product_id` - комплект.

Assembly использует `movement_type = kit_assembly`. Disassembly использует `movement_type = kit_disassembly`.

## Ошибки

- HTTP 400: невалидный или пустой `kit_components`, `quantity_per_kit <= 0`.
- HTTP 404: не найдена локация, комплект, component product или operation location при деактивации.
- HTTP 409: inactive location, location не разрешена для `kit_operations`, inactive/non-kit kit product, inactive component, недостаточно россыпи, container-only stock.
