"""供组合根和受管执行器使用的唯一公开门面；HTTP 只能走鉴权接口。"""

from .runtime import Providers as Providers, SemanticRuntime as SemanticRuntime
from .runtime import snapshot as snapshot, validate as validate, resolve as resolve
