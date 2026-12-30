"""厂商预设只辅助填写，不硬编码“最新模型”、价格、可用性或账户配额。

兼容协议不代表所有参数、工具或模型能力一致。管理员仍需核对所购区域、
套餐及官方模型ID；配置保存不进行网络请求，也不自动转向其他厂商。
"""

from typing import Any


def presets() -> list[dict[str, Any]]:
    """返回非敏感预设；每次生成新对象，防止请求修改污染后续调用。"""
    return [
        {
            "vendor": "deepseek",
            "label": "DeepSeek",
            "protocols": ["openai_chat", "openai_responses", "anthropic_messages"],
            "base_url": "https://api.deepseek.com",
            "docs_url": "https://api-docs.deepseek.com/",
            "default_output_limit_field": "max_tokens",
        },
        {
            "vendor": "qwen",
            "label": "Qwen / 阿里云百炼",
            "protocols": ["openai_chat", "anthropic_messages"],
            "base_url": "",
            "docs_url": "https://www.alibabacloud.com/help/en/model-studio/regions/",
            "notice": "按购买区域填写工作空间端点；区域、API Key和模型授权须一致",
        },
        {
            "vendor": "minimax",
            "label": "MiniMAX",
            "protocols": ["openai_chat", "anthropic_messages"],
            "base_url": "https://api.minimax.io/v1",
            "docs_url": "https://platform.minimax.io/docs/api-reference/api-overview",
            "notice": "国内/国际及订阅/按量计费端点须按实际账户核对",
        },
        {
            "vendor": "kimi",
            "label": "Kimi / Moonshot",
            "protocols": ["openai_chat"],
            "base_url": "https://api.moonshot.cn/v1",
            "docs_url": "https://platform.kimi.com/docs/api/chat",
            "default_output_limit_field": "max_completion_tokens",
            "notice": "国内与国际账户需核对对应端点",
        },
        {
            "vendor": "glm",
            "label": "GLM / 智谱",
            "protocols": ["openai_chat"],
            "base_url": "https://open.bigmodel.cn/api/paas/v4",
            "docs_url": "https://docs.bigmodel.cn/api-reference/模型-api/对话补全",
            "default_output_limit_field": "max_tokens",
            "notice": "按实际账户填写模型ID；兼容格式不代表支持所有推理、工具或多模态参数",
        },
        {
            "vendor": "anthropic",
            "label": "Claude / Anthropic",
            "protocols": ["anthropic_messages"],
            "base_url": "https://api.anthropic.com/v1",
            "docs_url": "https://platform.claude.com/docs/en/api/messages",
        },
        {
            "vendor": "openai",
            "label": "GPT / OpenAI",
            "protocols": ["openai_responses", "openai_chat"],
            "base_url": "https://api.openai.com/v1",
            "default_output_limit_field": "max_output_tokens",
            "docs_url": "https://developers.openai.com/api/docs/quickstart",
        },
        {
            "vendor": "custom",
            "label": "自定义兼容服务",
            "protocols": ["openai_chat", "openai_responses", "anthropic_messages"],
            "base_url": "",
            "notice": "仅可使用部署允许名单中的可信HTTPS域名；不自动启用匿名中转",
        },
    ]
