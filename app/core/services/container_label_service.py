"""Issue readable container identifiers and cache print-ready documents."""

from starlette.concurrency import run_in_threadpool

from app.core.services.label_service import LabelService


class ContainerLabelService:
    def __init__(self, repository):
        self.repository = repository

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
