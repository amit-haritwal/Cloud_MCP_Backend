"""
Security Middleware for Cloud MCP Control Platform

This module implements security middleware for request authentication,
authorization, and security headers.
"""

import time
from typing import Callable, Optional
from urllib.parse import urlparse

from fastapi import Request, Response, HTTPException, status
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
import structlog

from src.security.auth_manager import AuthManager
from src.database.connection import log_audit_event

logger = structlog.get_logger(__name__)

# Security headers
SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "X-XSS-Protection": "1; mode=block",
    "Strict-Transport-Security": "max-age=31536000; includeSubDomains",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "Content-Security-Policy": "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'",
}


class SecurityMiddleware:
    """Security middleware for FastAPI application."""
    
    def __init__(self, app):
        self.app = app
        self.auth_manager = AuthManager()
    
    async def __call__(self, scope, receive, send):
        """Process request through security middleware."""
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        
        # Create a custom send function to add security headers
        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                # Add security headers
                for key, value in SECURITY_HEADERS.items():
                    headers.append([key.lower().encode(), value.encode()])
                message["headers"] = headers
            await send(message)
        
        await self.app(scope, receive, send_with_headers)


class RateLimitMiddleware:
    """Rate limiting middleware."""
    
    def __init__(self, app, requests_per_minute: int = 100):
        self.app = app
        self.requests_per_minute = requests_per_minute
        self.requests = {}  # Simple in-memory store (use Redis in production)
    
    async def __call__(self, scope, receive, send):
        """Apply rate limiting."""
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        
        # For now, just pass through to the app
        # Rate limiting can be implemented at the FastAPI dependency level instead
        await self.app(scope, receive, send)


class PermissionChecker:
    """Utility class for checking permissions."""
    
    def __init__(self):
        self.auth_manager = AuthManager()
    
    def require_permission(self, permission: str):
        """Decorator to require specific permission."""
        def decorator(func):
            async def wrapper(request: Request, *args, **kwargs):
                if not hasattr(request.state, "user"):
                    raise HTTPException(
                        status_code=status.HTTP_401_UNAUTHORIZED,
                        detail="Authentication required"
                    )
                
                user = request.state.user
                
                # Check user permissions
                if hasattr(request.state, "api_key"):
                    # API key authentication
                    api_key = request.state.api_key
                    if not self.auth_manager.check_api_key_permissions(api_key, permission):
                        raise HTTPException(
                            status_code=status.HTTP_403_FORBIDDEN,
                            detail="Insufficient permissions"
                        )
                else:
                    # User token authentication
                    if not self.auth_manager.check_permissions(user, permission):
                        raise HTTPException(
                            status_code=status.HTTP_403_FORBIDDEN,
                            detail="Insufficient permissions"
                        )
                
                return await func(request, *args, **kwargs)
            return wrapper
        return decorator
    
    def require_role(self, role: str):
        """Decorator to require specific role."""
        def decorator(func):
            async def wrapper(request: Request, *args, **kwargs):
                if not hasattr(request.state, "user"):
                    raise HTTPException(
                        status_code=status.HTTP_401_UNAUTHORIZED,
                        detail="Authentication required"
                    )
                
                user = request.state.user
                if not user.has_role(role):
                    raise HTTPException(
                        status_code=status.HTTP_403_FORBIDDEN,
                        detail=f"Role '{role}' required"
                    )
                
                return await func(request, *args, **kwargs)
            return wrapper
        return decorator


# Global permission checker instance
permission_checker = PermissionChecker()
