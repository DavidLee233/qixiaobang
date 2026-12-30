"""知识检索局部组合工厂，HTTP 和问答公开门面共用同一部署选择。

唯一读取项为非秘密模式枚举；不加载 .env/凭据/路径，不注册任意提供方。
未设置保持旧关键词行为。错误配置明确失败，不静默选厂商或执行外部请求。
此工厂不改变问答真实调用开关，也不负责部署配置向容器的透传。
"""

import os

from .domain import require
from .local_vectors import LocalHashRetrieval


def local_retrieval() -> LocalHashRetrieval | None:
    """keyword 返回旧检索；local_vector 返回固定内置 CPU hash+词面重排。

    每次装配创建独立策略，无全局正文/向量缓存，不跨请求保留授权状态。
    同一服务实例的快照需由同一策略完成；运行中修改配置应重建服务实例。
    """
    mode = os.environ.get("QXB_KNOWLEDGE_RETRIEVAL_MODE", "keyword")
    require(
        mode in {"keyword", "local_vector"},
        503,
        "invalid_retrieval_mode",
        "知识检索模式须为 keyword 或 local_vector",
    )
    return LocalHashRetrieval() if mode == "local_vector" else None
