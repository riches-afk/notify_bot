from typing import Protocol

from relay_engine.domain.matrix_deletion import MatrixDeletionPlan


class MatrixDeletionInteraction(Protocol):
    async def confirm_deletion(self, plan: MatrixDeletionPlan) -> bool:
        """Show the complete secret-free plan, then await fresh manual confirmation."""
        ...
