class AppError(Exception):
    status_code = 500
    detail = "Internal server error"


class NotFoundError(AppError):
    status_code = 404
    detail = "Resource not found"


class ConflictError(AppError):
    status_code = 409
    detail = "Resource conflict"


class UnauthorizedError(AppError):
    status_code = 401
    detail = "Unauthorized"


class InsufficientFundsError(AppError):
    status_code = 402
    detail = "Insufficient funds"
