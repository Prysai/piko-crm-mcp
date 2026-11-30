"""One error type for every refusal. `code` is stable and machine-readable; `status` mirrors HTTP."""


class ToolError(Exception):
    def __init__(self, code='invalid_request', status=400, **extra):
        super().__init__(code)
        self.code, self.status, self.extra = code, status, extra

    def as_dict(self):
        return {'code': self.code, 'status': self.status} | self.extra


def bad(code='invalid_request', status=400, **extra):
    return ToolError(code, status, **extra)
