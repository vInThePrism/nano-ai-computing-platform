from enum import StrEnum

class TopologyInLevel(StrEnum):
    BLOCK = "block"
    HOST = "host"
    RACK = "rack"

    def __str__(self) -> str:
        return str(self.value)
