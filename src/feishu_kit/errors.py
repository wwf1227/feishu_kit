"""feishu_kit 异常体系。

底层一律抛异常，不返回错误字符串；FeishuAPIError 原样保留飞书返回的
code 与 msg，调用方据此可以区分「图太大」「格式不对」「频率超限」。
"""


class FeishuError(Exception):
    """本包所有异常的基类"""


class FeishuAuthError(FeishuError):
    """凭据无效，或拿不到 tenant_access_token。

    code/msg 为飞书接口原样返回的字段；凭据缺失等本地错误不涉及接口，
    两者均为 None。调用方可据此程序化区分「secret 无效」与「被限流」，
    不必去匹配消息子串。
    """

    def __init__(self, message, code=None, msg=None):
        self.code = code
        self.msg = msg
        super().__init__(message)


class FeishuAPIError(FeishuError):
    """接口返回 code != 0"""

    def __init__(self, code, msg, http_status=None, message=None):
        self.code = code
        self.msg = msg
        self.http_status = http_status
        super().__init__(
            message or f"飞书接口返回错误 code={code}, msg={msg}, HTTP={http_status}"
        )


class FeishuTransportError(FeishuError):
    """网络错误、超时、连接中断"""
