"""受控工具契约：每个查询模板 = 名称 + 参数 schema + 预置只读 SQL + 结果上限。

A1（结构化招聘数据问答）与 A2（公告原文 FTS 问答）共用这一个注册表：
A2 的检索也注册成 ToolSpec（SQL 走 FTS 查询），因此拒绝/引用/审计/评测只有一套实现。
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from hermes_platform.errors import InvalidParamError, TemplateNotFoundError


@dataclass(frozen=True)
class ParamSpec:
    name: str
    type: str = "str"  # str | int | bool
    required: bool = False
    default: Any = None
    enum: tuple[Any, ...] | None = None
    min_value: int | None = None
    max_value: int | None = None
    max_length: int | None = 64

    def validate(self, value: Any) -> Any:
        if self.type == "str":
            if not isinstance(value, str):
                raise InvalidParamError(f"参数 {self.name} 需为字符串", param=self.name)
            v = value.strip()
            if self.max_length is not None and len(v) > self.max_length:
                raise InvalidParamError(f"参数 {self.name} 超长（上限 {self.max_length}）", param=self.name)
        elif self.type == "int":
            if isinstance(value, bool) or not isinstance(value, (int, str)):
                raise InvalidParamError(f"参数 {self.name} 需为整数", param=self.name)
            try:
                v = int(value)
            except (TypeError, ValueError) as exc:
                raise InvalidParamError(f"参数 {self.name} 需为整数", param=self.name) from exc
            if self.min_value is not None and v < self.min_value:
                raise InvalidParamError(f"参数 {self.name} 不能小于 {self.min_value}", param=self.name)
            if self.max_value is not None and v > self.max_value:
                raise InvalidParamError(f"参数 {self.name} 不能大于 {self.max_value}", param=self.name)
        elif self.type == "bool":
            if isinstance(value, bool):
                v = value
            elif value in (0, 1, "0", "1", "true", "false", "True", "False"):
                v = str(value).lower() in ("1", "true")
            else:
                raise InvalidParamError(f"参数 {self.name} 需为布尔值", param=self.name)
        else:
            raise InvalidParamError(f"参数 {self.name} 类型 {self.type} 不受支持", param=self.name)
        if self.enum is not None and v not in self.enum:
            raise InvalidParamError(
                f"参数 {self.name} 只能取 {list(self.enum)}", param=self.name, allowed=list(self.enum)
            )
        return v

    def json_schema(self) -> dict:
        t = {"str": "string", "int": "integer", "bool": "boolean"}[self.type]
        schema: dict[str, Any] = {"type": t}
        if self.enum is not None:
            schema["enum"] = list(self.enum)
        if self.min_value is not None:
            schema["minimum"] = self.min_value
        if self.max_value is not None:
            schema["maximum"] = self.max_value
        if self.max_length is not None and self.type == "str":
            schema["maxLength"] = self.max_length
        if self.default is not None:
            schema["default"] = self.default
        return schema


@dataclass(frozen=True)
class ToolSpec:
    template_id: str  # 如 "T01"
    name: str  # 如 "active_jobs_by_region"
    description: str
    sql: str  # 只允许 SELECT / WITH，参数用 :name 命名绑定；不带 LIMIT（由执行器强制）
    params: tuple[ParamSpec, ...] = ()
    max_rows: int = 100
    id_field: str = "row_id"
    source_url_field: str = "source_url"
    data_as_of_field: str = "data_as_of"
    criteria_note: str = ""
    extras: dict = field(default_factory=dict)

    @property
    def key(self) -> str:
        return f"{self.template_id}:{self.name}"

    def validate_params(self, raw: Mapping[str, Any]) -> dict[str, Any]:
        if not isinstance(raw, Mapping):
            raise InvalidParamError("参数必须为对象")
        known = {p.name for p in self.params}
        unknown = set(raw) - known
        if unknown:
            raise InvalidParamError(f"未知参数: {sorted(unknown)}", unknown=sorted(unknown))
        out: dict[str, Any] = {}
        for p in self.params:
            if p.name in raw and raw[p.name] is not None:
                out[p.name] = p.validate(raw[p.name])
            elif p.required:
                raise InvalidParamError(f"缺少必填参数 {p.name}", param=p.name)
            elif p.default is not None:
                out[p.name] = p.default
        return out

    def json_schema(self) -> dict:
        return {
            "name": self.key,
            "description": self.description,
            "parameters": {
                "type": "object",
                "properties": {p.name: p.json_schema() for p in self.params},
                "required": [p.name for p in self.params if p.required],
                "additionalProperties": False,
            },
        }


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, ToolSpec] = {}

    def register(self, spec: ToolSpec, *, replace: bool = False) -> None:
        if spec.key in self._tools and not replace:
            raise ValueError(f"工具 {spec.key} 已注册")
        self._tools[spec.key] = spec

    def get(self, key: str) -> ToolSpec:
        """key 支持 'T01' / 'T01:active_jobs_by_region' / 'active_jobs_by_region'。"""
        if key in self._tools:
            return self._tools[key]
        for spec in self._tools.values():
            if spec.template_id == key or spec.name == key:
                return spec
        raise TemplateNotFoundError(f"未注册的查询模板: {key}", template=key)

    def keys(self) -> list[str]:
        return sorted(self._tools)

    def all(self) -> list[ToolSpec]:
        return [self._tools[k] for k in sorted(self._tools)]

    def export_schemas(self) -> list[dict]:
        return [spec.json_schema() for spec in self.all()]
