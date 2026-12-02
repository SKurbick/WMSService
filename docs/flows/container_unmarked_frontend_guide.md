# Контейнеры и товары без КИЗов: памятка для фронтенда

Дополнение 2026-12-01: [дерево контейнеров и новые операции](container_nesting_frontend_guide.md).
После миграции fill/extract поддерживают вложенные узлы, move переносит корень
с потомками, unpack-all сохраняет детей. PATCH статуса требует author/reason.

Статус: `CURRENT`. Проверено по коду 2026-11-26.
Все адреса, SKU, ID и ключи ниже — примеры; подставлять реальные значения.

## Операции

| Действие | Метод | Результат |
|---|---|---|
| Печать наклеек | `POST /api/containers/qr-labels` | PDF, контейнеры ещё не создаются |
| Создание пустого контейнера | `POST /api/containers/register` | Возвращает `container_id` |
| Упаковка / добавление товара | `POST /api/container-operations/fill` | Россыпь → контейнер на том же адресе |
| Частичное извлечение | `POST /api/container-operations/extract` | Контейнер → россыпь на его адресе |
| Полная распаковка | `POST /api/container-operations/unpack-all` | Весь товар → россыпь, контейнер становится empty |
| Перемещение целиком | `POST /api/container-operations/move` | Контейнер и содержимое → другой адрес одного склада |
| Изменение статуса | `PATCH /api/containers/{container_id}/status` | Изменение состояния; blocked этим методом не разблокируется |

## Примеры запросов

### Печать — POST /api/containers/qr-labels

```json
{
  "quantity": 100,
  "label_size": "58x40",
  "idempotency_key": "print-unique-001"
}
```

Количество 1–1000. Ответ HTTP 200 — PDF, обрабатывать как файл/Blob.
Этикетка 58 × 40 мм, печать 100%. Повтор с тем же ключом возвращает ту же пачку.

### Создание — POST /api/containers/register

```json
{
  "qr_code": "C-00001234",
  "container_type": "box",
  "location_code": "PUSHKINO-ПРИЁМКА",
  "contents": []
}
```

Для палеты — `pallet`. Ответ HTTP 201 содержит `container_id`; он нужен для операций
ниже. Существующий контейнер открывать по QR. `contents` обязательно пустой.

### Упаковка — POST /api/container-operations/fill

```json
{
  "source_system": "wms_front",
  "external_operation_id": "fill-unique-001",
  "author": "operator",
  "container_id": 123,
  "items": [
    {
      "external_line_id": "1",
      "product_id": "testwild",
      "quantity": "10.00",
      "batch_number": null,
      "kiz_codes": []
    }
  ]
}
```

Ответ HTTP 201. Метод добавляет количество к существующему содержимому.
Можно передать несколько SKU отдельными строками с уникальными `external_line_id`.
`quantity` передавать десятичной строкой. Для партии указать её точный `batch_number`.
`kiz_codes` можно опустить: по умолчанию `[]`.

### Частичное извлечение — POST /api/container-operations/extract

```json
{
  "source_system": "wms_front",
  "external_operation_id": "extract-unique-001",
  "author": "operator",
  "container_id": 123,
  "items": [
    {
      "external_line_id": "1",
      "product_id": "testwild",
      "quantity": "3.00",
      "batch_number": null,
      "kiz_codes": []
    }
  ]
}
```

Ответ HTTP 201. Три единицы становятся россыпью на адресе контейнера.
Если извлечено последнее содержимое, статус контейнера становится empty.

### Полная распаковка — POST /api/container-operations/unpack-all

```json
{
  "source_system": "wms_front",
  "external_operation_id": "unpack-unique-001",
  "author": "operator",
  "container_id": 123
}
```

Ответ HTTP 201. Состав определяется сервером: распаковывается всё содержимое,
включая КИЗы, если контейнер смешанный.

### Перемещение — POST /api/container-operations/move

```json
{
  "source_system": "wms_front",
  "external_operation_id": "move-unique-001",
  "author": "operator",
  "container_id": 123,
  "to_location_code": "PUSHKINO-A-01"
}
```

Ответ HTTP 201. Исходный адрес и состав сервер определяет сам.
Можно перемещать и пустой контейнер; целевой адрес должен быть активным.

### Статус — PATCH /api/containers/123/status

```json
{
  "status": "sealed"
}
```

Ответ HTTP 200. Статусы: empty/open/sealed/blocked. Нельзя назначить empty
контейнеру с содержимым; статус не является заменой распаковке.
Blocked этим endpoint не разблокируется.

## Просмотр

| Что показать | Запрос |
|---|---|
| Карточка, адрес, статус и содержимое | `GET /api/containers/C-00001234` |
| Остатки товаров и партий контейнера | `GET /api/inventory/container/C-00001234` |
| История движений | `GET /api/containers/C-00001234/history` |
| Контейнеры выбранного адреса | `GET /api/containers/location/45` |
| Контейнеры адреса с фильтрами | `GET /api/containers/location/45?status=open&container_type=box` |
| Россыпь на адресе перед упаковкой | `GET /api/inventory/location/45/loose` |

QR в path кодировать средствами URL-кодирования. После успешной операции обновлять
карточку и остатки; не считать локальные данные окончательным состоянием склада.

## Правила и повторы

- Товар должен быть уже учтён. Fill/extract/unpack-all/move сохраняют суммарное
  количество на складе; приход и списание со склада — отдельные процессы.
- Fill разрешён для empty/open, extract и unpack-all — для open,
  move — для empty/open/sealed. Blocked запрещает эти операции.
- Fill берёт доступную россыпь на **точном адресе контейнера**; дочерние адреса
  автоматически не суммируются. Без kiz_codes можно расходовать только часть
  остатка, не привязанную к активным КИЗам.
- Один fill/extract может содержать несколько товаров и выполняется атомарно.
  Ошибка одной строки откатывает весь запрос.
- Для переноса между контейнерами на одном адресе: extract из первого → fill во
  второй. Это два отдельных запроса без общей транзакции. При разных адресах
  между ними требуется перемещение товара или контейнера. Прямой атомарной
  команды «контейнер → контейнер» нет.
- Fill/move/extract/unpack-all: на каждую новую операцию новый external_operation_id.
  При потере ответа повторять **тот же payload и ключ**, сохраняя source_system
  и external_line_id. Повтор не создаст повторное движение; изменение состава
  с прежним ключом даст конфликт. Ключ учитывается вместе с типом операции.
- Register без ключа повтора: после потери ответа сначала GET по QR. При 409 открыть
  существующий контейнер и проверить его данные, не создавать другой QR автоматически.
- При 404 проверить существование сущности, при 409 сохранить черновик и показать
  причину, при 422 исправить поля. После таймаута исход операции может быть неизвестен.
- Consumer активации КИЗов не принимает неКИЗовое количество. Для описанных здесь
  операций использовать HTTP методы.

См. также [печать наклеек](container_labels.md),
[памятку по КИЗам](kiz_frontend_guide.md) и [карту API](../current/api_map.md).
