"""Shared domain error for commerce services (REST routers map to HTTP; MCP maps to tool errors)."""


class CommerceError(Exception):
    def __init__(self, code: str, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code