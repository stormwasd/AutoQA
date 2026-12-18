from typing import Annotated

from cryptography.fernet import Fernet
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from pydantic import Field, SecretStr, field_validator, model_validator
from sqlalchemy import update

from .auth import current_user
from .db import RuntimeConfig, User, transaction
from .schemas import SecretName, StrictModel
from .settings import Target, origin, settings


class SettingsRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def sanitized(request: Request):
            try:
                return await handler(request)
            except RequestValidationError as error:
                raise HTTPException(
                    422, [{"loc": item["loc"], "msg": item["msg"]} for item in error.errors()]
                ) from None

        return sanitized


router = APIRouter(prefix="/api/settings", route_class=SettingsRoute)
TargetId = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$")]


class ModelConfig(StrictModel):
    base_url: str = Field(default="", max_length=500)
    name: str = Field(default="", max_length=200)

    @field_validator("base_url")
    @classmethod
    def validate_endpoint(cls, value):
        if value:
            origin(value)
            if any(char in value for char in "?#\\") or any(ord(char) <= 32 for char in value):
                raise ValueError("模型地址须为不含查询、锚点或空格的 HTTP(S) 地址")
        return value.rstrip("/")

    @model_validator(mode="after")
    def complete_pair(self):
        if bool(self.base_url) != bool(self.name):
            raise ValueError("请同时填写模型地址和模型名称，或同时留空")
        return self


class ConfigUpdate(StrictModel):
    revision: int = Field(ge=0)
    targets: dict[TargetId, Target] = Field(max_length=100)
    model: ModelConfig
    model_key: SecretStr | None = None
    clear_model_key: bool = False
    secrets: dict[SecretName, SecretStr] = Field(default_factory=dict, max_length=100)
    remove_secrets: list[SecretName] = Field(default_factory=list, max_length=100)


def state(db):
    return db.get(RuntimeConfig, 1)


def targets_for(row):
    if row.payload is None:
        return settings().targets
    return {key: Target.model_validate(target) for key, target in row.payload["targets"].items()}


def model_for(row):
    if row.payload is None:
        cfg = settings()
        return {"base_url": cfg.model_base_url.rstrip("/"), "name": cfg.model_name}
    return row.payload["model"]


def model_key_for(row):
    value = (row.payload or {}).get("model_key")
    if value is None:
        if model_for(row)["base_url"] == settings().model_base_url.rstrip("/"):
            return settings().model_api_key.get_secret_value()
        return ""
    return decrypt(value) if value else ""


def secrets_for(row):
    values = {name: ("env", value) for name, value in settings().test_secrets.items()}
    for name, value in (row.payload or {}).get("secrets", {}).items():
        if value is None:
            values.pop(name, None)
        else:
            values[name] = ("db", value)
    return values


def cipher():
    key = settings().config_key.get_secret_value()
    if not key:
        raise HTTPException(503, "请先由部署管理员配置 AUTOQA_CONFIG_KEY，以加密保存凭据")
    try:
        return Fernet(key.encode())
    except ValueError:
        raise HTTPException(503, "凭据加密配置无效，请联系部署管理员") from None


def decrypt(value):
    return cipher().decrypt(value.encode()).decode()


def encrypt(value):
    raw = value.get_secret_value()
    if not raw or len(raw) > 4096:
        raise HTTPException(422, "凭据值须为 1–4096 个字符")
    return cipher().encrypt(raw.encode()).decode()


def secret_values(row, names):
    values = secrets_for(row)
    return {
        name: decrypt(values[name][1]) if values[name][0] == "db" else values[name][1].get_secret_value()
        for name in names
        if name in values
    }


def admin_user(user: User = Depends(current_user)):
    if not user.is_admin:
        raise HTTPException(403, "需要管理员权限")
    return user


def public_config(row):
    value = (row.payload or {}).get("model_key")
    return {
        "revision": row.revision,
        "targets": targets_for(row),
        "model": model_for(row),
        "model_key_configured": bool(model_key_for(row) if value is None else value),
        "secret_names": sorted(secrets_for(row)),
        "can_save_secrets": bool(settings().config_key.get_secret_value()),
    }


@router.get("")
def get_config(_: User = Depends(admin_user)):
    with transaction() as db:
        return public_config(state(db))


@router.post("")
def save_config(data: ConfigUpdate, _: User = Depends(admin_user)):
    with transaction() as db:
        row = state(db)
        if row.revision != data.revision:
            raise HTTPException(409, "设置已由其他管理员更新，请刷新后重试")
        prior = row.payload or {}
        old_model = model_for(row)
        model = data.model.model_dump()
        old_key = prior.get("model_key")
        has_key = bool(model_key_for(row) if old_key is None else old_key)
        if data.model_key is not None and data.clear_model_key:
            raise HTTPException(422, "请选择更新或清除模型密钥")
        if (
            old_model["base_url"] != model["base_url"]
            and has_key
            and not (data.model_key is not None or data.clear_model_key)
        ):
            raise HTTPException(422, "更改模型地址时，请重新填写 API Key 或选择清除旧密钥")
        if not model["base_url"] and data.model_key is not None:
            raise HTTPException(422, "请先填写模型连接信息")
        model_key = encrypt(data.model_key) if data.model_key is not None else old_key
        if data.clear_model_key:
            model_key = ""
        names = set(secrets_for(row))
        names.update(data.secrets)
        names.difference_update(data.remove_secrets)
        if set(data.secrets) & set(data.remove_secrets):
            raise HTTPException(422, "同一凭据不能同时更新和移除")
        for target in data.targets.values():
            if missing := target.secret_names - names:
                raise HTTPException(422, f"测试环境引用了未配置的凭据：{', '.join(sorted(missing))}")
        overrides = dict(prior.get("secrets", {}))
        overrides.update({name: encrypt(value) for name, value in data.secrets.items()})
        overrides.update(dict.fromkeys(data.remove_secrets))
        payload = {
            "targets": {key: target.model_dump(mode="json") for key, target in data.targets.items()},
            "model": model,
            "model_key": model_key,
            "secrets": overrides,
        }
        saved = db.execute(
            update(RuntimeConfig)
            .where(RuntimeConfig.id == 1, RuntimeConfig.revision == data.revision)
            .values(payload=payload, revision=data.revision + 1)
        )
        if saved.rowcount != 1:
            raise HTTPException(409, "设置已由其他管理员更新，请刷新后重试")
        db.refresh(row)
        return public_config(row)
