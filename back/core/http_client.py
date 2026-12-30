"""共用一份 TLS 证书配置。

在 Windows 上每新建一个 httpx 客户端都要同步加载一遍证书库（约 0.8 秒），
在异步接口里这样做会卡住整个服务。所有出站请求都复用这一份。
"""

from __future__ import annotations

import functools
import ssl

import certifi


@functools.lru_cache(maxsize=1)
def shared_ssl_context() -> ssl.SSLContext:
    return ssl.create_default_context(cafile=certifi.where())
