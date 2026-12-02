"""Доменные исключения"""


class DomainException(Exception):
    """Базовое исключение для доменных ошибок"""

    pass


# === Locations ===


class LocationNotFoundError(DomainException):
    """Локация не найдена"""

    pass


class ParentLocationInactiveError(DomainException):
    """Родительская локация неактивна"""

    pass


class LocationNotActiveError(DomainException):
    """Локация неактивна"""

    pass


# === Containers ===


class ContainerLabelConflictError(DomainException):
    """Label request conflicts with an existing batch or exhausted numbering."""

    def __init__(self, message: str, *, error_code: str):
        super().__init__(message)
        self.error_code = error_code


class ContainerNotFoundError(DomainException):
    """Контейнер не найден"""

    pass


class ContainerAlreadyExistsError(DomainException):
    """Контейнер с таким QR-кодом уже существует"""

    pass


class ContainerBlockedError(DomainException):
    """Контейнер заблокирован"""

    pass


class InsufficientContainerQuantityError(DomainException):
    """Недостаточное количество товара в контейнере"""

    pass


class ContainerContentsNotAllowedError(DomainException):
    """Containers must be created empty and filled through controlled operations."""

    pass


# === Inventory ===


class InsufficientInventoryError(DomainException):
    """Недостаточное количество товара на остатках"""

    pass


class InventoryNotFoundError(DomainException):
    """Остатки не найдены"""

    pass


class InventoryHistoryValidationError(DomainException):
    """Некорректные параметры запроса истории остатков."""

    pass


class OperationsHistoryValidationError(DomainException):
    """Некорректные параметры единого списка операций."""

    pass


class OperationsHistoryEventIdError(DomainException):
    """Некорректный event ID истории операций."""

    pass


class OperationsHistoryNotFoundError(DomainException):
    """Операция по event ID не найдена."""

    pass


class ReceiptHistoryValidationError(DomainException):
    """Некорректный запрос истории поступления."""

    pass


class ReceiptHistoryNotFoundError(DomainException):
    """Документ поступления не найден."""

    pass


# === Movements ===


class InvalidMovementError(DomainException):
    """Некорректное перемещение"""

    pass


class GenericContainerMovementNotAllowedError(DomainException):
    """The generic movement writer is restricted to loose inventory."""

    pass


class MovementNotFoundError(DomainException):
    """Перемещение не найдено"""

    pass


# === FBS ===


class AssemblyTasksAlreadyProcessedError(DomainException):
    """Не все сборочные задания удалось атомарно захватить для списания"""

    pass


class FbsShipmentItemsUpdateError(DomainException):
    """Не все FBS-позиции группы удалось атомарно отметить успешными"""

    pass


class InconsistentFbsShipmentError(DomainException):
    """СЗ отгружены, но не подтверждены success FBS item с movement_id."""

    pass


class FbsKizProcessingError(DomainException):
    def __init__(self, message: str, *, error_code: str, retryable: bool = False):
        super().__init__(message)
        self.error_code = error_code
        self.retryable = retryable


# === Products ===


class ProductNotFoundError(DomainException):
    """Товар не найден"""

    pass


# === Kit Operations ===


class KitOperationNotFoundError(DomainException):
    """Операция комплекта не найдена"""

    pass


class KitOperationValidationError(DomainException):
    """Некорректный запрос операции комплекта"""

    pass


class KitOperationConflictError(DomainException):
    """Конфликт состояния для операции комплекта"""

    pass


# === Re-sorting Operations ===


class ReSortingOperationNotFoundError(DomainException):
    pass


class ReSortingOperationValidationError(DomainException):
    pass


class ReSortingOperationConflictError(DomainException):
    pass


# === KIZ-aware operation idempotency ===


class KizOperationIdempotencyConflictError(DomainException):
    """Existing idempotency key was registered with another physical intent."""

    def __init__(self, message: str, *, operation_id: int):
        super().__init__(message)
        self.operation_id = operation_id


# === Container physical operations ===


class ContainerOperationConflictError(DomainException):
    """The container operation cannot be applied to the locked physical state."""


class ContainerOperationTimeoutError(ContainerOperationConflictError):
    """The whole container command exceeded its transaction budget."""


class ContainerOperationIdempotencyConflictError(DomainException):
    """Existing idempotency key belongs to another container physical intent."""

    def __init__(self, message: str, *, operation_id: int):
        super().__init__(message)
        self.operation_id = operation_id


class ContainerInventoryIntegrityError(DomainException):
    """Container projections disagree, so maintenance must roll back."""

    def __init__(self, message: str, *, diagnostics: list[dict]):
        super().__init__(message)
        self.diagnostics = diagnostics


# === Tasks ===


class TaskNotFoundError(DomainException):
    """Заявка не найдена"""

    pass


class TaskForbiddenError(DomainException):
    """Заявка не принадлежит данному пользователю"""

    pass


class TaskInvalidStatusError(DomainException):
    """Недопустимый переход статуса заявки"""

    pass


class TaskPermissionDeniedError(DomainException):
    """Недостаточно прав для выполнения операции с заявкой"""

    pass


class TaskItemNotFoundError(DomainException):
    """Позиция заявки не найдена"""

    pass


# === System ===


class RecalculateInventoryFromDateNotAllowedError(DomainException):
    """Частичный пересчет inventory по from_date временно запрещен"""

    pass


class NegativeCalculatedInventoryError(DomainException):
    """Пересчет inventory из movements дал отрицательный остаток"""

    pass


# === Notifications ===


class NotificationNotFoundError(DomainException):
    """Уведомление не найдено"""

    pass


# === KIZ Import ===


class KizImportMessageNotFoundError(DomainException):
    pass


class KizImportBusinessError(DomainException):
    def __init__(self, message: str, *, error_code: str):
        super().__init__(message)
        self.error_code = error_code


class KizImportConcurrentConflictError(DomainException):
    pass


class KizConflictError(DomainException):
    """DB KIZ guard отклонил физическую операцию."""

    def __init__(self, message: str, *, diagnostics=None, error_code="KIZ_CONFLICT"):
        super().__init__(message)
        self.diagnostics = diagnostics
        self.error_code = error_code


class KizActivationNotFoundError(DomainException):
    def __init__(self, message: str, *, error_code: str):
        super().__init__(message)
        self.error_code = error_code
