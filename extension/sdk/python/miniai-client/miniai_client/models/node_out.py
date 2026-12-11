from __future__ import annotations

from collections.abc import Mapping
from typing import Any, TypeVar, BinaryIO, TextIO, TYPE_CHECKING, Generator

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..types import UNSET, Unset

from typing import cast

if TYPE_CHECKING:
  from ..models.gpu_slot import GpuSlot





T = TypeVar("T", bound="NodeOut")



@_attrs_define
class NodeOut:
    """ 
        Attributes:
            name (str):
            gpu_model (str):
            capacity (int):
            used (int):
            free (int):
            reserved_for (None | str):
            gpus (list[GpuSlot]):
     """

    name: str
    gpu_model: str
    capacity: int
    used: int
    free: int
    reserved_for: None | str
    gpus: list[GpuSlot]
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)





    def to_dict(self) -> dict[str, Any]:
        from ..models.gpu_slot import GpuSlot # noqa: PLC0415
        name = self.name

        gpu_model = self.gpu_model

        capacity = self.capacity

        used = self.used

        free = self.free

        reserved_for: None | str
        reserved_for = self.reserved_for

        gpus = []
        for gpus_item_data in self.gpus:
            gpus_item = gpus_item_data.to_dict()
            gpus.append(gpus_item)




        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update({
            "name": name,
            "gpu_model": gpu_model,
            "capacity": capacity,
            "used": used,
            "free": free,
            "reserved_for": reserved_for,
            "gpus": gpus,
        })

        return field_dict



    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        from ..models.gpu_slot import GpuSlot # noqa: PLC0415
        d = dict(src_dict)
        name = d.pop("name")

        gpu_model = d.pop("gpu_model")

        capacity = d.pop("capacity")

        used = d.pop("used")

        free = d.pop("free")

        def _parse_reserved_for(data: object) -> None | str:
            if data is None:
                return data
            return cast(None | str, data)

        reserved_for = _parse_reserved_for(d.pop("reserved_for"))


        gpus = []
        _gpus = d.pop("gpus")
        for gpus_item_data in (_gpus):
            gpus_item = GpuSlot.from_dict(gpus_item_data)



            gpus.append(gpus_item)


        node_out = cls(
            name=name,
            gpu_model=gpu_model,
            capacity=capacity,
            used=used,
            free=free,
            reserved_for=reserved_for,
            gpus=gpus,
        )


        node_out.additional_properties = d
        return node_out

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
