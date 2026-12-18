import re
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator

Role = Literal["admin", "operator", "viewer", "ftp"]
Username = str
Effect = Literal["allow", "deny"]
Operation = Literal["create", "replace", "mkdir", "delete", "rename"]
MAX_ID = 2**63 - 1


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid")

    @field_validator("*", mode="before")
    @classmethod
    def valid_unicode(cls, value):
        if isinstance(value, str):
            try:
                value.encode("utf-8")
            except UnicodeEncodeError:
                raise ValueError("Invalid Unicode text") from None
        return value


def valid_password(value):
    if value is not None and (not value.strip() or any(ord(c) < 32 or ord(c) == 127 for c in value)):
        raise ValueError("Invalid password")
    return value

class Login(Model):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)


class UserCreate(Model):
    username: str = Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]{2,63}$")
    display_name: str = Field(min_length=1, max_length=80)
    role: Role = "ftp"
    password: str | None = Field(default=None, min_length=16, max_length=256)
    active: StrictBool = True

    @field_validator("password")
    @classmethod
    def clean_password(cls, value):
        return valid_password(value)

    @field_validator("display_name")
    @classmethod
    def clean_name(cls, value):
        value = value.strip()
        if not value or any(ord(c) < 32 for c in value):
            raise ValueError("Invalid name")
        return value


class UserPatch(Model):
    display_name: str | None = Field(default=None, min_length=1, max_length=80)
    role: Role | None = None
    active: StrictBool | None = None

    @field_validator("display_name")
    @classmethod
    def clean_name(cls, value):
        return UserCreate.clean_name(value) if value is not None else None


class PasswordReset(Model):
    password: str | None = Field(default=None, min_length=16, max_length=256)

    @field_validator("password")
    @classmethod
    def clean_password(cls, value):
        return valid_password(value)


class Permissions(Model):
    create: StrictBool
    replace: StrictBool
    mkdir: StrictBool
    delete: StrictBool
    rename: StrictBool


class RuleCreate(Model):
    user_id: int = Field(gt=0, le=MAX_ID, strict=True)
    scope_prefix: str = Field(min_length=1, max_length=2048)
    pattern: str = Field(min_length=1, max_length=512)
    permissions: Permissions
    effect: Effect = "allow"

    @field_validator("user_id", mode="before")
    @classmethod
    def numeric_id(cls, value):
        if isinstance(value, str) and re.fullmatch(r"[1-9][0-9]{0,18}", value):
            return int(value)
        return value


class RulePatch(Model):
    scope_prefix: str | None = Field(default=None, min_length=1, max_length=2048)
    pattern: str | None = Field(default=None, min_length=1, max_length=512)
    permissions: Permissions | None = None
    effect: Effect | None = None


class AccessCheck(Model):
    username: str = Field(min_length=1, max_length=64)
    operation: Operation
    path: str = Field(min_length=1, max_length=2048)
    target_path: str | None = Field(default=None, min_length=1, max_length=2048)

