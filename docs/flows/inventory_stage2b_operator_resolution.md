# Inventory Stage 2B — операторское разрешение расхождений

Инструкции для будущего UI, не новые права и не самостоятельное подтверждение физического
эффекта. Полный workflow: [Stage 2B](inventory_stage2b.md). Ниже `D` обозначает
`/api/inventory-documents/{document_id}`; все команды принимают свои существующие DTO,
автора, причину, UUID и текущую версию, где это предусмотрено контрактом.

## Общий порядок

Pending документ сначала вернуть через `POST D/return-to-count`, затем явно освободить
freeze через `POST D/freeze/release`. Внешние controlled операции фиксируются своими
транзакциями, не являются частью будущего inventory apply. После расследования/операций:
`POST D/freeze`, `POST D/freeze/confirm`, новая `POST D/identity-counts`, сканирование,
complete и новые финальные attempts всех loose items, submit, application-preview,
freeze/ready, apply. Область запущенного документа не расширяется; если нужна другая
область, требуется новый документ. Операторская аттестация не доказывает время неизвестных
физических действий. FBS invalidation требует восстановления окна и новых пересчётов.

| Случай | Действия и существующие API | Условия и результат | Повторный финальный count |
|---|---|---|---|
| Missing active loose КИЗ | `GET /api/kiz/{code}`, расследование; при подтверждённой потере `POST /api/kiz/{code}/deactivate` с причиной | Деактивация не списывает physical stock: количество становится unidentified. Недостача подтверждается отдельным безопасным inventory apply после нового пересчёта. Не деактивировать найденную в другом месте единицу | Все виды учёта после нового freeze |
| Missing contained КИЗ / holder не установлен достоверно | Карточка КИЗ и QR, расследование | `manual_escalation_required`: нельзя фиктивно extract отсутствующую единицу. Нужен отдельный разрешённый domain-процесс | После реального решения — все виды |
| Unknown КИЗ | `GET /api/kiz/{code}`, `POST /api/kiz/assign` | Только подтверждённый SKU/holder и реально существующая eligible unidentified capacity; assignment не создаёт количество. При отсутствии условий — escalation | Да, новый freeze |
| Registered без holder | Карточка, `POST /api/kiz/activate` | Explicit activation с существующим допустимым source/capacity. Registered не считается остатком произвольной локации. Если нет доказанной единицы/source — escalation | Да, новый freeze |
| Active КИЗ в другом адресе внутри scope | Исправленный финальный scan и штатный atomic inventory apply | Автоматический controlled transfer только между подтверждёнными frozen адресами и при точном lifecycle | Новая попытка при ошибочном скане; после invalidation — новое окно |
| КИЗ вне scope / смена holder | `POST /api/kiz-operations/transfer`, `POST /api/container-operations/extract`, `POST /api/container-operations/fill` | Только операция, соответствующая реальному перемещению, с explicit КИЗ и capacity. Не менять holder SQL. Межконтейнерный identity exchange без изменения количества не auto-apply | Да, новый freeze; при другой области новый документ |
| Missing QR | `GET /api/containers/{qr}`, поиск и расследование | `manual_escalation_required`. Нет штатной безопасной операции удаления потерянного контейнера с содержимым. Не делать фиктивный move или stock adjustment | После расследования и реального domain-решения |
| Unknown QR / QR вне scope | Карточка QR; `POST /api/containers/register`, `/api/container-operations/move`, `/api/container-operations/fill` | Проверить существование QR в другом адресе. Регистрация только пустого контейнера; fill перераспределяет существующий товар. Нельзя придумывать содержимое. Вне scope может требоваться новый документ | Да, новый freeze |
| Blocked QR | Карточка QR, расследование блокировки | `manual_escalation_required`; нет автоматического разблокирования через inventory. Не обходить guards PATCH/движением | После отдельного допустимого решения |
| Shipped/deactivated/error КИЗ | Карточка и история КИЗ | `manual_escalation_required`. Не делать обратную активацию shipped, новую идентичность или quantity adjust вместо lifecycle | Только после отдельного разрешённого domain-решения |
| Ошибка/дубликат скана | Новая `POST D/identity-counts`, затем scans и complete | Старые сканы сохраняются. UUID retry не создаёт повтор; новый UUID того же нормализованного кода — duplicate conflict. Первые 24 символа нормализуются существующим механизмом | Новая попытка в действующем окне либо новое окно при invalidation |
| Container total меньше корректных active КИЗ | Новый фактический пересчёт QR contents и КИЗ | `container_actual_less_than_identified`, `can_apply=false`. Quantity включает КИЗ, повторные сканы не дают дополнительную capacity | Да |

## Отображение и завершение

`complete.result.operator_guidance`, `GET D/identities` → `attempts[].result.operator_guidance`
и `application-preview.identity_plan.operator_guidance` содержат причины, инструкции и
`resolution_state`. `manual_resolution_available` означает наличие условно допустимого
API, не гарантию его успеха; при невыполненных prerequisites нужна эскалация.
`manual_escalation_required` должен явно оставаться видимым сотруднику. Исторические
результаты не переписываются; preview перепроверяет даже завершённую старой версией попытку.

Если безопасного решения нет, явно release freeze и выполнить
`POST D/close-without-adjustment` с причиной. Это окончательное закрытие без physical
исправления; snapshots, attempts, scans, исходные конфликты и history сохраняются.
UI обязан показывать «закрыто без применения, расхождения не разрешены», а не «исправлено».
Не выдавать инструкцию `allowed_operations` за авторизацию или доступность apply.
