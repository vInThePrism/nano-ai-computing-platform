from enum import StrEnum

class TrainingJobOutState(StrEnum):
    FINISHED = "Finished"
    PARTIAL = "PARTIAL"
    PENDING = "Pending"
    QUEUED = "Queued"
    RUNNING = "Running"

    def __str__(self) -> str:
        return str(self.value)
