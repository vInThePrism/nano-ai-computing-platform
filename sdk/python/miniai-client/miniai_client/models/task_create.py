from __future__ import annotations

from collections.abc import Mapping
from typing import Any, TypeVar, BinaryIO, TextIO, TYPE_CHECKING, Generator

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..types import UNSET, Unset

from ..types import UNSET, Unset
from typing import cast






T = TypeVar("T", bound="TaskCreate")



@_attrs_define
class TaskCreate:
    """ 
        Attributes:
            name (str):
            gpus (int):
            priority (int | Unset):  Default: 0.
            duration_s (float | None | Unset): Simulated run time; omit to finish manually
     """

    name: str
    gpus: int
    priority: int | Unset = 0
    duration_s: float | None | Unset = UNSET





    def to_dict(self) -> dict[str, Any]:
        name = self.name

        gpus = self.gpus

        priority = self.priority

        duration_s: float | None | Unset
        if isinstance(self.duration_s, Unset):
            duration_s = UNSET
        else:
            duration_s = self.duration_s


        field_dict: dict[str, Any] = {}

        field_dict.update({
            "name": name,
            "gpus": gpus,
        })
        if priority is not UNSET:
            field_dict["priority"] = priority
        if duration_s is not UNSET:
            field_dict["duration_s"] = duration_s

        return field_dict



    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        d = dict(src_dict)
        name = d.pop("name")

        gpus = d.pop("gpus")

        priority = d.pop("priority", UNSET)

        def _parse_duration_s(data: object) -> float | None | Unset:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(float | None | Unset, data)

        duration_s = _parse_duration_s(d.pop("duration_s", UNSET))


        task_create = cls(
            name=name,
            gpus=gpus,
            priority=priority,
            duration_s=duration_s,
        )

        return task_create

