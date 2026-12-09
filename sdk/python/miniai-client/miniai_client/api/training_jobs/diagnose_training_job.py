from http import HTTPStatus
from typing import Any, cast
from urllib.parse import quote

import httpx2

from ...client import AuthenticatedClient, Client
from ...types import Response, UNSET
from ... import errors

from ...models.diagnosis_out import DiagnosisOut
from ...models.problem import Problem
from typing import cast



def _get_kwargs(
    tenant: str,
    name: str,

) -> dict[str, Any]:
    

    

    

    _kwargs: dict[str, Any] = {
        "method": "get",
        "url": "/api/v1/training-jobs/{tenant}/{name}/diagnosis".format(tenant=quote(str(tenant), safe=""),name=quote(str(name), safe=""),),
    }


    return _kwargs



def _parse_response(*, client: AuthenticatedClient | Client, response: httpx2.Response) -> DiagnosisOut | Problem | None:
    if response.status_code == 200:
        response_200 = DiagnosisOut.from_dict(response.json())



        return response_200

    if response.status_code == 404:
        response_404 = Problem.from_dict(response.json())



        return response_404

    if response.status_code == 409:
        response_409 = Problem.from_dict(response.json())



        return response_409

    if response.status_code == 422:
        response_422 = Problem.from_dict(response.json())



        return response_422

    if client.raise_on_unexpected_status:
        raise errors.UnexpectedStatus(response.status_code, response.content)
    else:
        return None


def _build_response(*, client: AuthenticatedClient | Client, response: httpx2.Response) -> Response[DiagnosisOut | Problem]:
    return Response(
        status_code=HTTPStatus(response.status_code),
        content=response.content,
        headers=response.headers,
        parsed=_parse_response(client=client, response=response),
    )


def sync_detailed(
    tenant: str,
    name: str,
    *,
    client: AuthenticatedClient | Client,

) -> Response[DiagnosisOut | Problem]:
    """ Diagnose Training Job

     Why is it queued / slow / restarted? Control-plane and GPU facts, joined.

    Args:
        tenant (str):
        name (str):

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx2.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        Response[DiagnosisOut | Problem]
     """


    kwargs = _get_kwargs(
        tenant=tenant,
name=name,

    )

    response = client.get_httpx_client().request(
        **kwargs,
    )

    return _build_response(client=client, response=response)

def sync(
    tenant: str,
    name: str,
    *,
    client: AuthenticatedClient | Client,

) -> DiagnosisOut | Problem | None:
    """ Diagnose Training Job

     Why is it queued / slow / restarted? Control-plane and GPU facts, joined.

    Args:
        tenant (str):
        name (str):

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx2.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        DiagnosisOut | Problem
     """


    return sync_detailed(
        tenant=tenant,
name=name,
client=client,

    ).parsed

async def asyncio_detailed(
    tenant: str,
    name: str,
    *,
    client: AuthenticatedClient | Client,

) -> Response[DiagnosisOut | Problem]:
    """ Diagnose Training Job

     Why is it queued / slow / restarted? Control-plane and GPU facts, joined.

    Args:
        tenant (str):
        name (str):

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx2.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        Response[DiagnosisOut | Problem]
     """


    kwargs = _get_kwargs(
        tenant=tenant,
name=name,

    )

    response = await client.get_async_httpx_client().request(
        **kwargs
    )

    return _build_response(client=client, response=response)

async def asyncio(
    tenant: str,
    name: str,
    *,
    client: AuthenticatedClient | Client,

) -> DiagnosisOut | Problem | None:
    """ Diagnose Training Job

     Why is it queued / slow / restarted? Control-plane and GPU facts, joined.

    Args:
        tenant (str):
        name (str):

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx2.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        DiagnosisOut | Problem
     """


    return (await asyncio_detailed(
        tenant=tenant,
name=name,
client=client,

    )).parsed
