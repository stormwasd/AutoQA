import io
import json
from functools import lru_cache
from pathlib import Path

import boto3
from openapi_core import OpenAPI
from PIL import Image

from .db import Artifact, uid
from .settings import settings

LIMIT = 8 * 1024 * 1024


@lru_cache
def s3():
    return boto3.client("s3", endpoint_url=settings().s3_endpoint_url)


def store(key: str, data: bytes):
    conf = settings()
    if conf.s3_bucket:
        s3().put_object(Bucket=conf.s3_bucket, Key=key, Body=data)
    else:
        path = conf.evidence_dir / key
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)


def read(key: str) -> bytes:
    conf = settings()
    if conf.s3_bucket:
        with s3().get_object(Bucket=conf.s3_bucket, Key=key)["Body"] as stream:
            return stream.read()
    return (conf.evidence_dir / key).read_bytes()


def delete(key: str):
    conf = settings()
    if conf.s3_bucket:
        s3().delete_object(Bucket=conf.s3_bucket, Key=key)
    else:
        (conf.evidence_dir / key).unlink(missing_ok=True)


def add(db, *, data, kind, name, media_type, release_id=None, owner=None) -> Artifact:
    artifact = Artifact(
        id=uid(),
        key=f"artifacts/{uid()}",
        kind=kind,
        name=Path(name).name[:180],
        media_type=media_type,
        owner=owner,
        release_id=release_id,
    )
    store(artifact.key, data)
    db.add(artifact)
    return artifact


def load_spec(data: bytes) -> dict:
    spec = json.loads(data)
    if not isinstance(spec, dict) or not str(spec.get("openapi", "")).startswith(("3.0.", "3.1.")):
        raise ValueError("需要 OpenAPI 3.0 或 3.1 JSON 文件")
    pending = [spec]
    while pending:
        item = pending.pop()
        if isinstance(item, dict):
            if (
                any(
                    key in item and (not isinstance(item[key], str) or not item[key].startswith("#/"))
                    for key in ("$ref", "$dynamicRef", "$recursiveRef")
                )
                or "$id" in item
            ):
                raise ValueError("OpenAPI 文件仅支持本地引用")
            pending.extend(item.values())
        elif isinstance(item, list):
            pending.extend(item)
    return spec


def validate_upload(kind: str, data: bytes) -> str:
    if not data or len(data) > LIMIT:
        raise ValueError("文件大小须在 1 字节至 8 MiB 之间")
    if kind == "prototype":
        with Image.open(io.BytesIO(data), formats=["PNG", "JPEG"]) as picture:
            if picture.width * picture.height > 8_000_000:
                raise ValueError("原型图片最多支持 800 万像素")
            mime = Image.MIME[picture.format]
            picture.verify()
            return mime
    OpenAPI.from_dict(load_spec(data))
    return "application/json"
