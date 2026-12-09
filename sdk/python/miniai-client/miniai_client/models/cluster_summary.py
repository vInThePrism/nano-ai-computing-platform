from __future__ import annotations

from collections.abc import Mapping
from typing import Any, TypeVar, BinaryIO, TextIO, TYPE_CHECKING, Generator

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..types import UNSET, Unset

from typing import cast

if TYPE_CHECKING:
  from ..models.cluster_summary_tasks_by_status import ClusterSummaryTasksByStatus





T = TypeVar("T", bound="ClusterSummary")



@_attrs_define
class ClusterSummary:
    """ 
        Attributes:
            backend (str):
            placement (str):
            queueing (str):
            total_gpus (int):
            used_gpus (int):
            tasks_by_status (ClusterSummaryTasksByStatus):
     """

    backend: str
    placement: str
    queueing: str
    total_gpus: int
    used_gpus: int
    tasks_by_status: ClusterSummaryTasksByStatus
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)





    def to_dict(self) -> dict[str, Any]:
        from ..models.cluster_summary_tasks_by_status import ClusterSummaryTasksByStatus # noqa: PLC0415
        backend = self.backend

        placement = self.placement

        queueing = self.queueing

        total_gpus = self.total_gpus

        used_gpus = self.used_gpus

        tasks_by_status = self.tasks_by_status.to_dict()


        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update({
            "backend": backend,
            "placement": placement,
            "queueing": queueing,
            "total_gpus": total_gpus,
            "used_gpus": used_gpus,
            "tasks_by_status": tasks_by_status,
        })

        return field_dict



    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        from ..models.cluster_summary_tasks_by_status import ClusterSummaryTasksByStatus # noqa: PLC0415
        d = dict(src_dict)
        backend = d.pop("backend")

        placement = d.pop("placement")

        queueing = d.pop("queueing")

        total_gpus = d.pop("total_gpus")

        used_gpus = d.pop("used_gpus")

        tasks_by_status = ClusterSummaryTasksByStatus.from_dict(d.pop("tasks_by_status"))




        cluster_summary = cls(
            backend=backend,
            placement=placement,
            queueing=queueing,
            total_gpus=total_gpus,
            used_gpus=used_gpus,
            tasks_by_status=tasks_by_status,
        )


        cluster_summary.additional_properties = d
        return cluster_summary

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
