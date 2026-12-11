from enum import StrEnum

class TopologyInMode(StrEnum):
    PREFERRED = "preferred"
    REQUIRED = "required"

    def __str__(self) -> str:
        return str(self.value)
