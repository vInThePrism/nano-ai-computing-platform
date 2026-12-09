from __future__ import annotations

from collections.abc import Mapping
from typing import Any, TypeVar, BinaryIO, TextIO, TYPE_CHECKING, Generator

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..types import UNSET, Unset

from ..models.training_job_out_state import TrainingJobOutState
from typing import cast






T = TypeVar("T", bound="TrainingJobOut")



@_attrs_define
class TrainingJobOut:
    """ 
        Attributes:
            name (str):
            tenant (str):
            replicas (int):
            gpus_per_replica (int):
            priority (None | str):
            state (TrainingJobOutState):
            running (int):
            nodes (list[str]):
            racks (list[str]):
            cluster_queue (None | str):
            preempted (None | str):
            reason (None | str):
     """

    name: str
    tenant: str
    replicas: int
    gpus_per_replica: int
    priority: None | str
    state: TrainingJobOutState
    running: int
    nodes: list[str]
    racks: list[str]
    cluster_queue: None | str
    preempted: None | str
    reason: None | str
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)





    def to_dict(self) -> dict[str, Any]:
        name = self.name

        tenant = self.tenant

        replicas = self.replicas

        gpus_per_replica = self.gpus_per_replica

        priority: None | str
        priority = self.priority

        state = self.state.value

        running = self.running

        nodes = self.nodes



        racks = self.racks



        cluster_queue: None | str
        cluster_queue = self.cluster_queue

        preempted: None | str
        preempted = self.preempted

        reason: None | str
        reason = self.reason


        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update({
            "name": name,
            "tenant": tenant,
            "replicas": replicas,
            "gpus_per_replica": gpus_per_replica,
            "priority": priority,
            "state": state,
            "running": running,
            "nodes": nodes,
            "racks": racks,
            "cluster_queue": cluster_queue,
            "preempted": preempted,
            "reason": reason,
        })

        return field_dict



    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        d = dict(src_dict)
        name = d.pop("name")

        tenant = d.pop("tenant")

        replicas = d.pop("replicas")

        gpus_per_replica = d.pop("gpus_per_replica")

        def _parse_priority(data: object) -> None | str:
            if data is None:
                return data
            return cast(None | str, data)

        priority = _parse_priority(d.pop("priority"))


        state = TrainingJobOutState(d.pop("state"))




        running = d.pop("running")

        nodes = cast(list[str], d.pop("nodes"))


        racks = cast(list[str], d.pop("racks"))


        def _parse_cluster_queue(data: object) -> None | str:
            if data is None:
                return data
            return cast(None | str, data)

        cluster_queue = _parse_cluster_queue(d.pop("cluster_queue"))


        def _parse_preempted(data: object) -> None | str:
            if data is None:
                return data
            return cast(None | str, data)

        preempted = _parse_preempted(d.pop("preempted"))


        def _parse_reason(data: object) -> None | str:
            if data is None:
                return data
            return cast(None | str, data)

        reason = _parse_reason(d.pop("reason"))


        training_job_out = cls(
            name=name,
            tenant=tenant,
            replicas=replicas,
            gpus_per_replica=gpus_per_replica,
            priority=priority,
            state=state,
            running=running,
            nodes=nodes,
            racks=racks,
            cluster_queue=cluster_queue,
            preempted=preempted,
            reason=reason,
        )


        training_job_out.additional_properties = d
        return training_job_out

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
