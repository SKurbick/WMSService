# Свободные остатки по зоне

`GET /api/inventory/location/{location_id}/availability`

Передайте числовой `location_id` зоны. Ответ — массив строк по товарам. Физический остаток включает выбранную зону и её дочерние локации.

```json
[
  {
    "product_id": "wild1605",
    "physical_qty": 10,
    "reserved_qty": 2,
    "new_assembly_task": 3,
    "free_qty": 8,
    "shortage_qty": 0
  }
]
```

- `physical_qty` — физический остаток в статусе `available` внутри зоны.
- `reserved_qty` — активный резерв по товару во всей WMS без СЗ в `new`.
- `new_assembly_task` — число активных СЗ в `new` по товару во всей WMS.
- `free_qty` — `physical_qty - reserved_qty`. Может быть отрицательным.
- `shortage_qty` — `max(reserved_qty - physical_qty, 0)`.

Для колонки «Свободный остаток» используйте `free_qty` из ответа. Не суммируйте его между зонами, поскольку в каждой зоне вычитается один и тот же глобальный резерв.

---

# Тележки

Методы работы с тележками и наполнения виртуальных остатков доступны только в тестовой версии WMS.

Тележка регистрируется как контейнер с типом `trolley`. Для чтения карточки используется `qr_code`, для операций с тележкой — числовой `container_id`.

## Регистрация и просмотр

| Метод | Назначение |
|---|---|
| `POST /api/containers/qr-labels` | Получить PDF с QR-наклейками. |
| `POST /api/containers/register` | Зарегистрировать пустую тележку. Ответ содержит `container_id`. |
| `GET /api/containers/{qr_code}` | Получить карточку, статус, текущий адрес и содержимое. |
| `GET /api/containers/location/{location_id}?container_type=trolley` | Получить тележки на указанном адресе. Фильтр `status` необязателен. |
| `GET /api/inventory/container/{qr_code}` | Получить остатки по товарам и партиям в тележке. |
| `GET /api/containers/{qr_code}/history` | Получить историю товарных движений. |
| `GET /api/container-trees/{container_id}/tree` | Получить дерево вложенности. |
| `GET /api/container-trees/{container_id}/summary` | Получить сводку товара в тележке и её вложенных контейнерах. |

Пример тела запроса регистрации.

```json
{
  "qr_code": "C-00001234",
  "container_type": "trolley",
  "location_code": "A-01",
  "contents": []
}
```

Список тележек возвращается по точному `location_id`. Дочерние адреса в выборку не входят.

## Операции

| Метод | Действие |
|---|---|
| `POST /api/container-operations/fill` | Загрузить доступную россыпь с текущего адреса. |
| `POST /api/container-operations/extract` | Извлечь выбранный товар в россыпь на текущем адресе. |
| `POST /api/container-operations/unpack-all` | Выгрузить весь товар, размещённый непосредственно в тележке. |
| `POST /api/container-operations/move` | Переместить самостоятельную тележку с содержимым и вложенными контейнерами на другой адрес того же склада. |
| `POST /api/container-operations/status` | Изменить статус тележки. |
| `POST /api/container-operations/attach` | Вложить контейнер в тележку или тележку в другой контейнер на том же адресе. |
| `POST /api/container-operations/detach` | Снять тележку или вложенный контейнер с указанного родителя. |
| `POST /api/container-operations/detach-all` | Снять все непосредственно вложенные контейнеры с тележки. |
| `POST /api/container-operations/reparent` | Сменить родителя тележки или вложенного контейнера. |

В запросах передаются `container_id`, `source_system`, `external_operation_id` и `author`. Для загрузки и извлечения передаётся `items`, для перемещения — `to_location_code`, для смены статуса — `status` и `reason`. Для `attach` и `detach` указывается `parent_container_id`, для `reparent` — `old_parent_container_id` и `new_parent_container_id`. При повторе запроса сохраняйте исходное тело и ключ операции.

ФБС-отгрузка работает с россыпью. Перед отгрузкой товар в тележке нужно извлечь на адрес через `extract`.

[Примеры товарных операций](container_unmarked_frontend_guide.md) · [Вложенность и статусы](container_nesting_frontend_guide.md) · [Печать QR-наклеек](container_labels.md)
