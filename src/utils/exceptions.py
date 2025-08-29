"""
Common Exceptions

This module defines custom exceptions used throughout the Cloud MCP Control Platform.
"""

from typing import Dict, Any, Optional


class CloudMCPException(Exception):
    """Base exception for Cloud MCP Control Platform"""
    
    def __init__(
        self,
        message: str,
        error_code: str = "UNKNOWN_ERROR",
        details: Optional[Dict[str, Any]] = None,
        cause: Optional[Exception] = None
    ):
        super().__init__(message)
        self.message = message
        self.error_code = error_code
        self.details = details or {}
        self.cause = cause
    
    def to_dict(self) -> Dict[str, Any]:
        """Convert exception to dictionary for API responses"""
        return {
            "error": self.error_code,
            "message": self.message,
            "details": self.details
        }


class AuthenticationException(CloudMCPException):
    """Raised when authentication fails"""
    
    def __init__(self, message: str = "Authentication failed", **kwargs):
        super().__init__(message, error_code="AUTH_FAILED", **kwargs)


class AuthorizationException(CloudMCPException):
    """Raised when user doesn't have required permissions"""
    
    def __init__(self, message: str = "Insufficient permissions", **kwargs):
        super().__init__(message, error_code="INSUFFICIENT_PERMISSIONS", **kwargs)


class ResourceNotFoundException(CloudMCPException):
    """Raised when a requested resource is not found"""
    
    def __init__(self, resource_id: str, resource_type: str = "resource", **kwargs):
        message = f"{resource_type.title()} '{resource_id}' not found"
        details = {"resource_id": resource_id, "resource_type": resource_type}
        super().__init__(message, error_code="RESOURCE_NOT_FOUND", details=details, **kwargs)


class ResourceConflictException(CloudMCPException):
    """Raised when a resource operation conflicts with current state"""
    
    def __init__(self, resource_id: str, operation: str, current_state: str, **kwargs):
        message = f"Cannot {operation} resource '{resource_id}' in state '{current_state}'"
        details = {
            "resource_id": resource_id,
            "operation": operation,
            "current_state": current_state
        }
        super().__init__(message, error_code="RESOURCE_CONFLICT", details=details, **kwargs)


class CloudProviderException(CloudMCPException):
    """Raised when cloud provider operations fail"""
    
    def __init__(self, provider: str, operation: str, message: str, **kwargs):
        full_message = f"{provider} {operation} failed: {message}"
        details = {"provider": provider, "operation": operation}
        super().__init__(full_message, error_code="CLOUD_PROVIDER_ERROR", details=details, **kwargs)


class DeploymentException(CloudMCPException):
    """Raised when deployment operations fail"""
    
    def __init__(self, deployment_id: str, stage: str, message: str, **kwargs):
        full_message = f"Deployment '{deployment_id}' failed at {stage}: {message}"
        details = {"deployment_id": deployment_id, "stage": stage}
        super().__init__(full_message, error_code="DEPLOYMENT_FAILED", details=details, **kwargs)


class ValidationException(CloudMCPException):
    """Raised when input validation fails"""
    
    def __init__(self, field: str, value: Any, reason: str, **kwargs):
        message = f"Validation failed for field '{field}': {reason}"
        details = {"field": field, "value": str(value), "reason": reason}
        super().__init__(message, error_code="VALIDATION_ERROR", details=details, **kwargs)


class ConfigurationException(CloudMCPException):
    """Raised when configuration is invalid or missing"""
    
    def __init__(self, config_key: str, message: str, **kwargs):
        full_message = f"Configuration error for '{config_key}': {message}"
        details = {"config_key": config_key}
        super().__init__(full_message, error_code="CONFIGURATION_ERROR", details=details, **kwargs)


class RateLimitException(CloudMCPException):
    """Raised when rate limits are exceeded"""
    
    def __init__(self, limit: int, window: int, retry_after: Optional[int] = None, **kwargs):
        message = f"Rate limit exceeded: {limit} requests per {window} seconds"
        details = {"limit": limit, "window": window}
        if retry_after:
            details["retry_after"] = retry_after
        super().__init__(message, error_code="RATE_LIMIT_EXCEEDED", details=details, **kwargs)


class MCPProtocolException(CloudMCPException):
    """Raised when MCP protocol operations fail"""
    
    def __init__(self, operation: str, message: str, **kwargs):
        full_message = f"MCP protocol error during {operation}: {message}"
        details = {"operation": operation}
        super().__init__(full_message, error_code="MCP_PROTOCOL_ERROR", details=details, **kwargs)


class DatabaseException(CloudMCPException):
    """Raised when database operations fail"""
    
    def __init__(self, operation: str, message: str, **kwargs):
        full_message = f"Database error during {operation}: {message}"
        details = {"operation": operation}
        super().__init__(full_message, error_code="DATABASE_ERROR", details=details, **kwargs)


# Exception handlers for FastAPI
from fastapi import Request, HTTPException
from fastapi.responses import JSONResponse


async def cloud_mcp_exception_handler(request: Request, exc: CloudMCPException) -> JSONResponse:
    """Global exception handler for CloudMCPException"""
    status_code = 500
    
    # Map exception types to HTTP status codes
    if isinstance(exc, AuthenticationException):
        status_code = 401
    elif isinstance(exc, AuthorizationException):
        status_code = 403
    elif isinstance(exc, ResourceNotFoundException):
        status_code = 404
    elif isinstance(exc, (ResourceConflictException, ValidationException)):
        status_code = 400
    elif isinstance(exc, RateLimitException):
        status_code = 429
    
    return JSONResponse(
        status_code=status_code,
        content=exc.to_dict()
    )


async def http_exception_handler(request: Request, exc: HTTPException) -> JSONResponse:
    """Handle FastAPI HTTPExceptions"""
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "error": f"HTTP_{exc.status_code}",
            "message": exc.detail,
            "details": {}
        }
    )


async def general_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """Handle unexpected exceptions"""
    return JSONResponse(
        status_code=500,
        content={
            "error": "INTERNAL_SERVER_ERROR",
            "message": "An unexpected error occurred",
            "details": {"type": type(exc).__name__}
        }
    )
