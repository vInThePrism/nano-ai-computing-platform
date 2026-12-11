from __future__ import annotations

from collections.abc import Mapping
from typing import Any, TypeVar, BinaryIO, TextIO, TYPE_CHECKING, Generator

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..types import UNSET, Unset

from typing import cast

if TYPE_CHECKING:
  from ..models.finding_out import FindingOut





T = TypeVar("T", bound="DiagnosisOut")



@_attrs_define
class DiagnosisOut:
    """ 
        Attributes:
            tenant (str):
            job (str):
            root_cause (None | str):
            findings (list[FindingOut]):
     """

    tenant: str
    job: str
    root_cause: None | str
    findings: list[FindingOut]
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)





    def to_dict(self) -> dict[str, Any]:
        from ..models.finding_out import FindingOut # noqa: PLC0415
        tenant = self.tenant

        job = self.job

        root_cause: None | str
        root_cause = self.root_cause

        findings = []
        for findings_item_data in self.findings:
            findings_item = findings_item_data.to_dict()
            findings.append(findings_item)




        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update({
            "tenant": tenant,
            "job": job,
            "root_cause": root_cause,
            "findings": findings,
        })

        return field_dict



    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        from ..models.finding_out import FindingOut # noqa: PLC0415
        d = dict(src_dict)
        tenant = d.pop("tenant")

        job = d.pop("job")

        def _parse_root_cause(data: object) -> None | str:
            if data is None:
                return data
            return cast(None | str, data)

        root_cause = _parse_root_cause(d.pop("root_cause"))


        findings = []
        _findings = d.pop("findings")
        for findings_item_data in (_findings):
            findings_item = FindingOut.from_dict(findings_item_data)



            findings.append(findings_item)


        diagnosis_out = cls(
            tenant=tenant,
            job=job,
            root_cause=root_cause,
            findings=findings,
        )


        diagnosis_out.additional_properties = d
        return diagnosis_out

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
