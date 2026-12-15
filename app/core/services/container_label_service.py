"""Issue readable container identifiers and cache print-ready documents."""

import re

from starlette.concurrency import run_in_threadpool

from app.core.schemas.container_labels import ContainerLabelCheckResponse
from app.core.services.label_service import LabelService


class ContainerLabelService:
    def __init__(self, repository):
        self.repository = repository

    async def check(self, qr_code: str) -> ContainerLabelCheckResponse:
        issued = False
        if re.fullmatch(r"C-[0-9]{8}", qr_code):
            issued = await self.repository.is_issued(int(qr_code[2:]))
        return ContainerLabelCheckResponse(qr_code=qr_code, issued=issued)

    async def generate(self, request):
        batch = await self.repository.allocate(request)
        if batch["pdf_data"] is None:
            pdf = await run_in_threadpool(
                LabelService().generate_container_labels_pdf,
                batch["first_number"],
                batch["last_number"],
            )
            batch = await self.repository.save_pdf(batch["batch_id"], pdf)
        return batch
