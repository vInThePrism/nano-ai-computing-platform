from __future__ import annotations

from collections.abc import Mapping
from typing import Any, TypeVar, BinaryIO, TextIO, TYPE_CHECKING, Generator

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..types import UNSET, Unset

from ..models.training_job_create_priority import TrainingJobCreatePriority
from ..models.training_job_create_tenant import TrainingJobCreateTenant
from ..types import UNSET, Unset
from typing import cast

if TYPE_CHECKING:
  from ..models.topology_in import TopologyIn





T = TypeVar("T", bound="TrainingJobCreate")



@_attrs_define
class TrainingJobCreate:
    """ 
        Attributes:
            name (str):
            tenant (TrainingJobCreateTenant):
            replicas (int | Unset): Workers (ranks); a gang Default: 1.
            gpus_per_replica (int | Unset):  Default: 8.
            priority (TrainingJobCreatePriority | Unset):  Default: TrainingJobCreatePriority.NORMAL.
            topology (None | TopologyIn | Unset): Keep all ranks inside one block/rack/host
            duration_s (float | None | Unset):
     """

    name: str
    tenant: TrainingJobCreateTenant
    replicas: int | Unset = 1
    gpus_per_replica: int | Unset = 8
    priority: TrainingJobCreatePriority | Unset = TrainingJobCreatePriority.NORMAL
    topology: None | TopologyIn | Unset = UNSET
    duration_s: float | None | Unset = UNSET





    def to_dict(self) -> dict[str, Any]:
        from ..models.topology_in import TopologyIn # noqa: PLC0415
        name = self.name

        tenant = self.tenant.value

        replicas = self.replicas

        gpus_per_replica = self.gpus_per_replica

        priority: str | Unset = UNSET
        if not isinstance(self.priority, Unset):
            priority = self.priority.value


        topology: dict[str, Any] | None | Unset
        if isinstance(self.topology, Unset):
            topology = UNSET
        elif isinstance(self.topology, TopologyIn):
            topology = self.topology.to_dict()
        else:
            topology = self.topology

        duration_s: float | None | Unset
        if isinstance(self.duration_s, Unset):
            duration_s = UNSET
        else:
            duration_s = self.duration_s


        field_dict: dict[str, Any] = {}

        field_dict.update({
            "name": name,
            "tenant": tenant,
        })
        if replicas is not UNSET:
            field_dict["replicas"] = replicas
        if gpus_per_replica is not UNSET:
            field_dict["gpus_per_replica"] = gpus_per_replica
        if priority is not UNSET:
            field_dict["priority"] = priority
        if topology is not UNSET:
            field_dict["topology"] = topology
        if duration_s is not UNSET:
            field_dict["duration_s"] = duration_s

        return field_dict



    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        from ..models.topology_in import TopologyIn # noqa: PLC0415
        d = dict(src_dict)
        name = d.pop("name")

        tenant = TrainingJobCreateTenant(d.pop("tenant"))




        replicas = d.pop("replicas", UNSET)

        gpus_per_replica = d.pop("gpus_per_replica", UNSET)

        _priority = d.pop("priority", UNSET)
        priority: TrainingJobCreatePriority | Unset
        if isinstance(_priority,  Unset):
            priority = UNSET
        else:
            priority = TrainingJobCreatePriority(_priority)




        def _parse_topology(data: object) -> None | TopologyIn | Unset:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            try:
                if not isinstance(data, dict):
                    raise TypeError()
                topology_type_0 = TopologyIn.from_dict(data)



                return topology_type_0
            except (TypeError, ValueError, AttributeError, KeyError):
                pass
            return cast(None | TopologyIn | Unset, data)

        topology = _parse_topology(d.pop("topology", UNSET))


        def _parse_duration_s(data: object) -> float | None | Unset:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(float | None | Unset, data)

        duration_s = _parse_duration_s(d.pop("duration_s", UNSET))


        training_job_create = cls(
            name=name,
            tenant=tenant,
            replicas=replicas,
            gpus_per_replica=gpus_per_replica,
            priority=priority,
            topology=topology,
            duration_s=duration_s,
        )

        return training_job_create

