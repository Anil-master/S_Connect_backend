"""MongoDB helpers: model <-> document conversion and client setup (PyMongo async API)."""

from __future__ import annotations

from datetime import UTC, date, datetime, time
from enum import Enum
from typing import Any

from pydantic import BaseModel
from pymongo import AsyncMongoClient
from pymongo.asynchronous.database import AsyncDatabase


def _bsonable(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _bsonable(v) for k, v in value.items()}
    if isinstance(value, list | tuple | set | frozenset):
        return [_bsonable(v) for v in value]
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, date) and not isinstance(value, datetime):
        return datetime.combine(value, time(), tzinfo=UTC)  # BSON has no date-only type
    return value


def to_doc(model: BaseModel, id_field: str = "id") -> dict[str, Any]:
    doc: dict[str, Any] = _bsonable(model.model_dump())
    if id_field in doc:
        doc["_id"] = doc.pop(id_field)
    return doc


def from_doc[M: BaseModel](cls: type[M], doc: dict[str, Any] | None, id_field: str = "id") -> M | None:
    if doc is None:
        return None
    data = dict(doc)
    if "_id" in data:
        _id = data.pop("_id")
        if id_field:
            data[id_field] = _id
    return cls.model_validate(data)


def make_client(url: str) -> AsyncMongoClient[dict[str, Any]]:
    # tz_aware=True: datetimes come back as aware UTC (Tech Spec 1.5).
    return AsyncMongoClient(url, tz_aware=True, retryWrites=True)


def database(client: AsyncMongoClient[dict[str, Any]], name: str) -> AsyncDatabase[dict[str, Any]]:
    return client[name]
