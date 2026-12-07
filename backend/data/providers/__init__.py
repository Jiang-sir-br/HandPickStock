"""多源行情适配层。

每个子模块实现一个 Provider，registry 负责按优先级链式降级。
对外只暴露 registry，调用方不需要知道具体有哪些源。
"""
from . import registry

__all__ = ["registry"]
