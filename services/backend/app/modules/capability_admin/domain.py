"""纯规则：模板只是文字，登记只是元数据，任何内容均不产生执行权限。"""

from dataclasses import dataclass
from typing import Any
import json
import re


@dataclass
class CapabilityError(Exception):
    status: int
    code: str
    message: str


def require(condition: bool, status: int, code: str, message: str) -> None:
    if not condition:
        raise CapabilityError(status, code, message)


def text(value: Any, limit: int, label: str) -> str:
    """拒绝空白、NUL 和超长文本；不渲染表达式、不调用解释器。保留合法正文原样。"""
    require(isinstance(value, str), 422, "capability_invalid", f"{label}必须为纯文本")
    require(
        bool(value.strip())
        and len(value) <= limit
        and "\x00" not in value
        and "\ufffd" not in value
        and not any(0xD800 <= ord(char) <= 0xDFFF for char in value),
        422,
        "capability_invalid",
        f"{label}为空、过长或含非法字符",
    )
    return str(value)


def validate_content(kind: str, content: dict[str, Any]) -> dict[str, Any]:
    """只接受白名单字段。JSON Schema 仅保存供后续审查，不在本阶段编译或取远程引用。

    MCP 的只读标记是待人工审核声明，不能充当执行保障。连接器只能是受控符号名，
    无 URL、stdio、脚本、环境变量、凭据或任意命令字段，因而登记本身无出站能力。
    """
    if kind == "skill":
        require(set(content) == {"plain_prompt"}, 422, "capability_invalid", "技能仅允许纯文本提示词")
        return {"plain_prompt": text(content["plain_prompt"], 24000, "提示词")}
    require(
        kind == "mcp" and set(content) == {"connector_key", "tools"},
        422,
        "capability_invalid",
        "MCP 登记字段不符合要求",
    )
    key = text(content["connector_key"], 100, "连接器标识")
    require(
        re.fullmatch(r"[a-z][a-z0-9_.-]{0,99}", key) is not None,
        422,
        "capability_invalid",
        "连接器标识只能为受控符号名",
    )
    tools = content["tools"]
    require(
        isinstance(tools, list) and 1 <= len(tools) <= 20,
        422,
        "capability_invalid",
        "每版本需要 1 至 20 个明确登记工具",
    )
    names: set[str] = set()
    for tool in tools:
        require(
            isinstance(tool, dict)
            and set(tool) == {"name", "description", "read_only", "input_schema", "output_schema"},
            422,
            "capability_invalid",
            "工具字段不符合要求",
        )
        name = text(tool["name"], 100, "工具名")
        require(
            re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_.-]{0,99}", name) is not None and name not in names,
            422,
            "capability_invalid",
            "工具名称无效或重复",
        )
        names.add(name)
        text(tool["description"], 2000, "工具说明")
        require(tool["read_only"] is True, 422, "capability_read_only_required", "当前只允许登记只读工具")
        for field in ("input_schema", "output_schema"):
            schema = tool[field]
            require(
                isinstance(schema, dict) and schema.get("type") == "object",
                422,
                "capability_invalid",
                "工具输入输出必须为对象架构",
            )
            # 不接受任何引用，避免未来集成时将外部地址当作可自动解析资源。
            pending: list[Any] = [schema]
            count = 0
            while pending:
                current = pending.pop()
                count += 1
                require(count <= 2000, 422, "capability_invalid", "工具架构过于复杂")
                if isinstance(current, dict):
                    require(
                        not ({"$ref", "$dynamicRef", "$id"} & current.keys()),
                        422,
                        "capability_invalid",
                        "工具架构不允许引用或外部标识",
                    )
                    pending.extend(current.values())
                elif isinstance(current, list):
                    pending.extend(current)
    try:
        encoded = json.dumps(content, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, UnicodeError, RecursionError) as exc:
        raise CapabilityError(422, "capability_invalid", "登记内容必须是有限 JSON 数据") from exc
    require(len(encoded) <= 64000, 422, "capability_invalid", "登记内容过大")
    return content
