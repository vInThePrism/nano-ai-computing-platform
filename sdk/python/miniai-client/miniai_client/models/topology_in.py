from __future__ import annotations

from collections.abc import Mapping
from typing import Any, TypeVar, BinaryIO, TextIO, TYPE_CHECKING, Generator

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..types import UNSET, Unset

from ..models.topology_in_level import TopologyInLevel
from ..models.topology_in_mode import TopologyInMode






T = TypeVar("T", bound="TopologyIn")



@_attrs_define
class TopologyIn:
    """ 
        Attributes:
            mode (TopologyInMode):
            level (TopologyInLevel):
     """

    mode: TopologyInMode
    level: TopologyInLevel





    def to_dict(self) -> dict[str, Any]:
        mode = self.mode.value

        level = self.level.value


        field_dict: dict[str, Any] = {}

        field_dict.update({
            "mode": mode,
            "level": level,
        })

        return field_dict



    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        d = dict(src_dict)
        mode = TopologyInMode(d.pop("mode"))




        level = TopologyInLevel(d.pop("level"))




        topology_in = cls(
            mode=mode,
            level=level,
        )

        return topology_in

