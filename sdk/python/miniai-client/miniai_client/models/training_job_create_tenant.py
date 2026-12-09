from enum import StrEnum

class TrainingJobCreateTenant(StrEnum):
    QUANT = "quant"
    RESEARCH = "research"

    def __str__(self) -> str:
        return str(self.value)
