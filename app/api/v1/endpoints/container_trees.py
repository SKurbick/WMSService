"""Чтения для подготовки структурных и товарных операций фронтом."""

from typing import Annotated, Literal
from fastapi import APIRouter, Depends, Path, Query
from app.api.v1.dependencies import get_db_pool
from app.core.services.container_tree_read_service import ContainerTreeReadService

router = APIRouter(prefix="/container-trees", tags=["Контейнеры"])
PositiveId = Annotated[int, Path(gt=0, description="ID контейнера")]


@router.get(
    "/location/{location_id}",
    summary="Контейнеры на адресе с пагинацией",
    description="Возвращает корни либо все узлы на точном адресе. ID и QR используются в структурных операциях. after — последний ID предыдущей страницы.",
)
async def browse_containers(
    location_id: Annotated[int, Path(gt=0, description="ID адреса")],
    roots_only: bool = Query(True, description="Показывать только самостоятельные корни"),
    after: int = Query(0, ge=0, description="Последний ID предыдущей страницы"),
    limit: int = Query(100, ge=1, le=500, description="Размер страницы"),
    pool=Depends(get_db_pool),
):
    return await ContainerTreeReadService(pool).browse(
        location_id, roots_only=roots_only, after=after, limit=limit
    )


@router.get(
    "/{container_id}/{view}",
    summary="Дерево, состав и доступность операций контейнера",
    description="tree: поддерево, корень и предки; children: непосредственные дети; contents: прямой товар с КИЗами; summary: состав всех узлов и итог без двойного учёта; parents: подходящие родители на том же адресе; availability: проверки выбранного узла и пары с parent_id; history: журнал товарных и структурных операций, статусов с сохранёнными результатами. Для children/parents/history поддерживаются after/limit. Прежняя товарная история остаётся в /containers/{qr_code}/history.",
)
async def read_container_tree(
    container_id: PositiveId,
    view: Literal["tree", "children", "contents", "summary", "parents", "availability", "history"],
    parent_id: int
    | None = Query(None, gt=0, description="Целевой родитель для проверки пары в availability"),
    after: int = Query(
        0, ge=0, description="Курсор предыдущей страницы для children/parents/history"
    ),
    limit: int = Query(
        100, ge=1, le=500, description="Размер страницы для children/parents/history"
    ),
    pool=Depends(get_db_pool),
):
    return await ContainerTreeReadService(pool).read(
        container_id, view, parent_id=parent_id, after=after, limit=limit
    )
