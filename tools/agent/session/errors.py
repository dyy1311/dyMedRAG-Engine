"""会话层错误。缺实现与业务拒绝都用这一个类，消息写明是哪一步。"""


class SessionError(Exception):
    """主 agent 会话拒绝或尚未实现。"""
