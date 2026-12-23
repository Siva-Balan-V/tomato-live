class AppError(Exception):
    status_code = 500
    detail = "Internal server error"

    def __init__(self, detail: str | None = None):
        self.detail = detail or self.__class__.detail
        super().__init__(self.detail)


class NotFoundError(AppError):
    status_code = 404
    detail = "Resource not found"


class ConflictError(AppError):
    status_code = 409
    detail = "Resource conflict"


class UnauthorizedError(AppError):
    status_code = 401
    detail = "Unauthorized"


class ForbiddenError(AppError):
    status_code = 403
    detail = "Forbidden"


class InvalidRequestError(AppError):
    status_code = 422
    detail = "Invalid request"


class InsufficientFundsError(AppError):
    status_code = 402
    detail = "Insufficient funds"


class PayloadTooLargeError(AppError):
    status_code = 413
    detail = "Request body too large"


class ServiceUnavailableError(AppError):
    status_code = 503
    detail = "Service temporarily unavailable"
