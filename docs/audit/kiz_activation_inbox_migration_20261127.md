# Применение миграции inbox активации КИЗов — 2026-11-27

Статус: `AUDIT`. Выполнено по явному запросу пользователя.

- БД: production `vector_db`, подключение из `.env`; credentials не сохранялись в отчёт.
- Файл: [20261124_add_kiz_activation_inbox.sql](../../scripts/migrations/20261124_add_kiz_activation_inbox.sql).
- SHA-256: `f01377011fc8b87c0b71aec8fd3fa1b64dd7671c8adade4366ba4142a2c74a1d`.
- До применения обе таблицы отсутствовали. Проверены prerequisites: KIZ operations,
  activation authorizations, container operations и функция container C1.
- SQL применён без изменения содержимого, со своими BEGIN/COMMIT и lock timeout 10 секунд.

## Результат проверки

Отдельная read-only проверка выполнена **2026-11-27 13:56:20 UTC**:

| Объект | Результат |
|---|---|
| `wms.kiz_activation_requests` | Создана; столбцы и ограничения соответствуют миграции |
| `wms.kiz_activation_messages` | Создана; столбцы и ограничения соответствуют миграции |
| Уникальность source_system/external_operation_id | Подтверждена |
| FK messages.request_id → requests.request_id | Подтверждён |
| Identity sequences двух таблиц | Подтверждены |
| `idx_kiz_activation_messages_pending` | Valid/ready; предикат status=pending |
| Права runtime-роли | SELECT/INSERT/UPDATE таблиц и USAGE sequences доступны |
| Количество строк | 0 в requests, 0 в messages |

Первый скрипт проверки завершился ошибкой сериализации метаданных при печати JSON
уже после COMMIT. Повторное применение DDL не выполнялось. После исправления вывода
структура и права независимо подтверждены в read-only режиме.

Миграция не содержит изменений остатков, КИЗов, контейнеров, функций или триггеров.
Consumer не включался, сообщения из RabbitMQ не обрабатывались, env не менялся.
Функциональные записи или тесты на production не выполнялись.

Следующий шаг — настроить и запустить сервис с согласованным items-контрактом;
см. [описание consumer](../flows/kiz_activation_queue.md).
