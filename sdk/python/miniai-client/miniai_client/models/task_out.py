from __future__ import annotations

from collections.abc import Mapping
from typing import Any, TypeVar, BinaryIO, TextIO, TYPE_CHECKING, Generator

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..types import UNSET, Unset

from ..models.task_status import TaskStatus
from ..types import UNSET, Unset
from typing import cast






T = TypeVar("T", bound="TaskOut")



@_attrs_define
class TaskOut:
    """ 
        Attributes:
            id (str):
            name (str):
            gpus (int):
            priority (int):
            status (TaskStatus):
            node (None | str):
            gpu_ids (list[int]):
            created_at (float):
            started_at (float | None):
            finished_at (float | None):
            reason (None | str):
            duration_s (float | None):
            queue_position (int | None | Unset):
     """

    id: str
    name: str
    gpus: int
    priority: int
    status: TaskStatus
    node: None | str
    gpu_ids: list[int]
    created_at: float
    started_at: float | None
    finished_at: float | None
    reason: None | str
    duration_s: float | None
    queue_position: int | None | Unset = UNSET
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)





    def to_dict(self) -> dict[str, Any]:
        id = self.id

        name = self.name

        gpus = self.gpus

        priority = self.priority

        status = self.status.value

        node: None | str
        node = self.node

        gpu_ids = self.gpu_ids



        created_at = self.created_at

        started_at: float | None
        started_at = self.started_at

        finished_at: float | None
        finished_at = self.finished_at

        reason: None | str
        reason = self.reason

        duration_s: float | None
        duration_s = self.duration_s

        queue_position: int | None | Unset
        if isinstance(self.queue_position, Unset):
            queue_position = UNSET
        else:
            queue_position = self.queue_position


        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update({
            "id": id,
            "name": name,
            "gpus": gpus,
            "priority": priority,
            "status": status,
            "node": node,
            "gpu_ids": gpu_ids,
            "created_at": created_at,
            "started_at": started_at,
            "finished_at": finished_at,
            "reason": reason,
            "duration_s": duration_s,
        })
        if queue_position is not UNSET:
            field_dict["queue_position"] = queue_position

        return field_dict



    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        d = dict(src_dict)
        id = d.pop("id")

        name = d.pop("name")

        gpus = d.pop("gpus")

        priority = d.pop("priority")

        status = TaskStatus(d.pop("status"))




        def _parse_node(data: object) -> None | str:
            if data is None:
                return data
            return cast(None | str, data)

        node = _parse_node(d.pop("node"))


        gpu_ids = cast(list[int], d.pop("gpu_ids"))


        created_at = d.pop("created_at")

        def _parse_started_at(data: object) -> float | None:
            if data is None:
                return data
            return cast(float | None, data)

        started_at = _parse_started_at(d.pop("started_at"))


        def _parse_finished_at(data: object) -> float | None:
            if data is None:
                return data
            return cast(float | None, data)

        finished_at = _parse_finished_at(d.pop("finished_at"))


        def _parse_reason(data: object) -> None | str:
            if data is None:
                return data
            return cast(None | str, data)

        reason = _parse_reason(d.pop("reason"))


        def _parse_duration_s(data: object) -> float | None:
            if data is None:
                return data
            return cast(float | None, data)

        duration_s = _parse_duration_s(d.pop("duration_s"))


        def _parse_queue_position(data: object) -> int | None | Unset:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(int | None | Unset, data)

        queue_position = _parse_queue_position(d.pop("queue_position", UNSET))


        task_out = cls(
            id=id,
            name=name,
            gpus=gpus,
            priority=priority,
            status=status,
            node=node,
            gpu_ids=gpu_ids,
            created_at=created_at,
            started_at=started_at,
            finished_at=finished_at,
            reason=reason,
            duration_s=duration_s,
            queue_position=queue_position,
        )


        task_out.additional_properties = d
        return task_out

    @property
    def additional_keys(self) -> list[str]:
        return list(self.additional_properties.keys())

    def __getitem__(self, key: str) -> Any:
        return self.additional_properties[key]

    def __setitem__(self, key: str, value: Any) -> None:
        self.additional_properties[key] = value

    def __delitem__(self, key: str) -> None:
        del self.additional_properties[key]

    def __contains__(self, key: str) -> bool:
        return key in self.additional_properties
