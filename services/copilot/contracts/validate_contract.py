#!/usr/bin/env python3
"""DES-03 契约校验：tools.contract.json 每个 tool_spec 能构造 ToolSpec + SQL 过 check_select_only + 输出列/拒答 reason 齐全。

用法：D:/python/python.exe services/copilot/contracts/validate_contract.py
退出码 0 全部可构造；1 有失败。
"""
from __future__ import annotations

import json
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT / "platform"))
sys.path.insert(0, str(ROOT / "services" / "copilot"))

from hermes_copilot.composer import REFUSAL_REASONS  # noqa: E402
from hermes_copilot.executor import check_select_only  # noqa: E402
from hermes_copilot.tools import ParamSpec, ToolSpec  # noqa: E402

SPEC_KEYS = {"template_id", "name", "description", "sql", "max_rows", "id_field", "source_url_field", "data_as_of_field", "criteria_note"}
PARAM_KEYS = {"name", "type", "required", "default", "enum", "min_value", "max_value", "max_length"}


def build_tool_spec(t: dict) -> ToolSpec:
    params = tuple(ParamSpec(**{k: v for k, v in p.items() if k in PARAM_KEYS}) for p in t.get("params", []))
    kw = {k: v for k, v in t.items() if k in SPEC_KEYS}
    kw["params"] = params
    return ToolSpec(**kw)


def main() -> int:
    contract = json.loads((HERE / "tools.contract.json").read_text(encoding="utf-8"))
    errors: list[str] = []
    keys = set()
    for t in contract["tools"]:
        tid = t.get("template_id", "?")
        try:
            spec = build_tool_spec(t)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{tid}: ToolSpec 构造失败: {exc}")
            continue
        keys.add(spec.key)
        try:
            sql = check_select_only(spec.sql)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{tid}: SQL 未过 check_select_only: {exc}")
            continue
        for col in contract["required_output_columns"]:
            if col not in sql:
                errors.append(f"{tid}: SQL 缺少必需输出列 {col}")
        if spec.template_id not in sql and tid not in ("T09", "T11"):
            pass  # 模板 id 不必出现在 SQL 里
        # 参数名必须在 SQL 里以 :name 形式出现（除无参数模板）
        for p in spec.params:
            if f":{p.name}" not in sql:
                errors.append(f"{tid}: 参数 :{p.name} 未在 SQL 中使用")

    # 拒答 reason 必须覆盖 composer.REFUSAL_REASONS
    refusal_md = (HERE / "refusal_matrix.md").read_text(encoding="utf-8")
    for reason in REFUSAL_REASONS:
        if f"**{reason}**" not in refusal_md:
            errors.append(f"refusal_matrix.md 缺少 reason {reason}")

    print(f"tools={len(contract['tools'])} constructed_ok={len(keys)} refusal_reasons={list(REFUSAL_REASONS)}")
    if errors:
        print("CONTRACT VALIDATION FAILED:")
        for e in errors:
            print(" -", e)
        return 1
    print("CONTRACT VALIDATION OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
