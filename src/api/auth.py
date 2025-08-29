"""
Authentication API Routes

This module implements the authentication endpoints for login, logout,
user registration, and token management.
"""

from datetime import timedelta
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, status, Request
from fastapi.security import OAuth2PasswordBearer, OAuth2PasswordRequestForm
from pydantic import BaseModel, EmailStr
import structlog

from src.security.auth_manager import AuthManager
from src.database.models import User, ApiKey
from src.database.connection import get_db_session, log_audit_event
from src.security.middleware import permission_checker

logger = structlog.get_logger(__name__)

# Create router
auth_router = APIRouter()

# OAuth2 scheme for token authentication
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/v1/auth/login")

# Auth manager instance
auth_manager = AuthManager()


# Pydantic models
class UserCreate(BaseModel):
    username: str
    email: EmailStr
    password: str
    roles: Optional[List[str]] = ["user"]


class UserResponse(BaseModel):
    id: int
    username: str
    email: str
    roles: List[str]
    is_active: bool
    created_at: str
    last_login: Optional[str] = None

    class Config:
        from_attributes = True


class TokenResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in: int


class ApiKeyCreate(BaseModel):
    name: str
    permissions: List[str]
    expires_days: Optional[int] = None


class ApiKeyResponse(BaseModel):
    id: int
    name: str
    key: Optional[str] = None  # Only returned on creation
    permissions: List[str]
    is_active: bool
    created_at: str
    expires_at: Optional[str] = None
    last_used: Optional[str] = None

    class Config:
        from_attributes = True


class PasswordChange(BaseModel):
    current_password: str
    new_password: str


# Dependency to get current user
async def get_current_user(request: Request) -> User:
    """Get the current authenticated user."""
    if not hasattr(request.state, "user"):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return request.state.user


@auth_router.post("/login", response_model=TokenResponse)
async def login(
    request: Request,
    form_data: OAuth2PasswordRequestForm = Depends()
):
    """
    Authenticate user and return access and refresh tokens.
    
    Args:
        form_data: OAuth2 form data with username and password
        
    Returns:
        TokenResponse with access and refresh tokens
    """
    try:
        # Authenticate user
        user = await auth_manager.authenticate_user(form_data.username, form_data.password)
        
        if not user:
            await log_audit_event(
                action="login_failed",
                result="error",
                metadata={"username": form_data.username, "reason": "invalid_credentials"},
                ip_address=request.client.host if request.client else None,
                user_agent=request.headers.get("user-agent")
            )
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Incorrect username or password",
                headers={"WWW-Authenticate": "Bearer"},
            )
        
        # Create tokens
        access_token_expires = timedelta(minutes=auth_manager.access_token_expire_minutes)
        access_token = auth_manager.create_access_token(
            data={"sub": str(user.id), "username": user.username, "roles": user.roles},
            expires_delta=access_token_expires
        )
        
        refresh_token = auth_manager.create_refresh_token(
            data={"sub": str(user.id), "username": user.username}
        )
        
        # Log successful login
        await log_audit_event(
            action="login_success",
            result="success",
            user_id=user.id,
            ip_address=request.client.host if request.client else None,
            user_agent=request.headers.get("user-agent")
        )
        
        logger.info("User logged in successfully", user_id=user.id, username=user.username)
        
        return TokenResponse(
            access_token=access_token,
            refresh_token=refresh_token,
            expires_in=auth_manager.access_token_expire_minutes * 60
        )
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Login failed", error=str(e))
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Login failed"
        )


@auth_router.post("/register", response_model=UserResponse)
async def register(
    request: Request,
    user_data: UserCreate
):
    """
    Register a new user.
    
    Args:
        user_data: User registration data
        
    Returns:
        UserResponse with created user information
    """
    try:
        # Create user
        user = await auth_manager.create_user(
            username=user_data.username,
            email=user_data.email,
            password=user_data.password,
            roles=user_data.roles
        )
        
        # Log user creation
        await log_audit_event(
            action="user_registered",
            result="success",
            user_id=user.id,
            metadata={"username": user.username, "email": user.email, "roles": user.roles},
            ip_address=request.client.host if request.client else None,
            user_agent=request.headers.get("user-agent")
        )
        
        logger.info("User registered successfully", user_id=user.id, username=user.username)
        
        return UserResponse(
            id=user.id,
            username=user.username,
            email=user.email,
            roles=user.roles,
            is_active=user.is_active,
            created_at=user.created_at.isoformat(),
            last_login=user.last_login.isoformat() if user.last_login else None
        )
        
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e)
        )
    except Exception as e:
        logger.error("Registration failed", error=str(e))
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Registration failed"
        )


@auth_router.post("/refresh", response_model=TokenResponse)
async def refresh_token(
    request: Request,
    refresh_token: str
):
    """
    Refresh access token using refresh token.
    
    Args:
        refresh_token: Valid refresh token
        
    Returns:
        TokenResponse with new access token
    """
    try:
        # Verify refresh token
        payload = auth_manager.verify_token(refresh_token, "refresh")
        if not payload:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid refresh token"
            )
        
        user_id = payload.get("sub")
        if not user_id:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid refresh token"
            )
        
        # Get user
        async with get_db_session() as session:
            from sqlalchemy import select
            result = await session.execute(
                select(User).where(User.id == int(user_id), User.is_active == True)
            )
            user = result.scalar_one_or_none()
            
            if not user:
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="User not found or inactive"
                )
        
        # Create new access token
        access_token_expires = timedelta(minutes=auth_manager.access_token_expire_minutes)
        access_token = auth_manager.create_access_token(
            data={"sub": str(user.id), "username": user.username, "roles": user.roles},
            expires_delta=access_token_expires
        )
        
        # Create new refresh token
        new_refresh_token = auth_manager.create_refresh_token(
            data={"sub": str(user.id), "username": user.username}
        )
        
        logger.info("Token refreshed", user_id=user.id)
        
        return TokenResponse(
            access_token=access_token,
            refresh_token=new_refresh_token,
            expires_in=auth_manager.access_token_expire_minutes * 60
        )
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Token refresh failed", error=str(e))
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Token refresh failed"
        )


@auth_router.get("/me", response_model=UserResponse)
async def get_current_user_info(
    current_user: User = Depends(get_current_user)
):
    """
    Get current user information.
    
    Returns:
        UserResponse with current user information
    """
    return UserResponse(
        id=current_user.id,
        username=current_user.username,
        email=current_user.email,
        roles=current_user.roles,
        is_active=current_user.is_active,
        created_at=current_user.created_at.isoformat(),
        last_login=current_user.last_login.isoformat() if current_user.last_login else None
    )


@auth_router.post("/change-password")
async def change_password(
    request: Request,
    password_data: PasswordChange,
    current_user: User = Depends(get_current_user)
):
    """
    Change user password.
    
    Args:
        password_data: Current and new password
        current_user: Authenticated user
        
    Returns:
        Success message
    """
    try:
        # Verify current password
        if not auth_manager.verify_password(password_data.current_password, current_user.password_hash):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Current password is incorrect"
            )
        
        # Update password
        new_password_hash = auth_manager.get_password_hash(password_data.new_password)
        
        async with get_db_session() as session:
            from sqlalchemy import select
            result = await session.execute(
                select(User).where(User.id == current_user.id)
            )
            user = result.scalar_one()
            user.password_hash = new_password_hash
            await session.commit()
        
        # Log password change
        await log_audit_event(
            action="password_changed",
            result="success",
            user_id=current_user.id,
            ip_address=request.client.host if request.client else None,
            user_agent=request.headers.get("user-agent")
        )
        
        logger.info("Password changed", user_id=current_user.id)
        
        return {"message": "Password changed successfully"}
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Password change failed", user_id=current_user.id, error=str(e))
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Password change failed"
        )


@auth_router.post("/api-keys", response_model=ApiKeyResponse)
async def create_api_key(
    request: Request,
    api_key_data: ApiKeyCreate,
    current_user: User = Depends(get_current_user)
):
    """
    Create a new API key for the current user.
    
    Args:
        api_key_data: API key creation data
        current_user: Authenticated user
        
    Returns:
        ApiKeyResponse with created API key (key only returned once)
    """
    try:
        from datetime import datetime, timedelta
        
        expires_at = None
        if api_key_data.expires_days:
            expires_at = datetime.utcnow() + timedelta(days=api_key_data.expires_days)
        
        # Create API key
        api_key, api_key_record = await auth_manager.create_api_key(
            user_id=current_user.id,
            name=api_key_data.name,
            permissions=api_key_data.permissions,
            expires_at=expires_at
        )
        
        # Log API key creation
        await log_audit_event(
            action="api_key_created",
            result="success",
            user_id=current_user.id,
            metadata={"api_key_name": api_key_data.name, "permissions": api_key_data.permissions},
            ip_address=request.client.host if request.client else None,
            user_agent=request.headers.get("user-agent")
        )
        
        logger.info("API key created", user_id=current_user.id, api_key_name=api_key_data.name)
        
        return ApiKeyResponse(
            id=api_key_record.id,
            name=api_key_record.name,
            key=api_key,  # Only returned on creation
            permissions=api_key_record.permissions,
            is_active=api_key_record.is_active,
            created_at=api_key_record.created_at.isoformat(),
            expires_at=api_key_record.expires_at.isoformat() if api_key_record.expires_at else None
        )
        
    except Exception as e:
        logger.error("API key creation failed", user_id=current_user.id, error=str(e))
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="API key creation failed"
        )


@auth_router.get("/api-keys", response_model=List[ApiKeyResponse])
async def list_api_keys(
    current_user: User = Depends(get_current_user)
):
    """
    List all API keys for the current user.
    
    Args:
        current_user: Authenticated user
        
    Returns:
        List of ApiKeyResponse objects (without key values)
    """
    try:
        async with get_db_session() as session:
            from sqlalchemy import select
            result = await session.execute(
                select(ApiKey).where(ApiKey.user_id == current_user.id)
            )
            api_keys = result.scalars().all()
        
        return [
            ApiKeyResponse(
                id=api_key.id,
                name=api_key.name,
                permissions=api_key.permissions,
                is_active=api_key.is_active,
                created_at=api_key.created_at.isoformat(),
                expires_at=api_key.expires_at.isoformat() if api_key.expires_at else None,
                last_used=api_key.last_used.isoformat() if api_key.last_used else None
            )
            for api_key in api_keys
        ]
        
    except Exception as e:
        logger.error("Failed to list API keys", user_id=current_user.id, error=str(e))
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to list API keys"
        )


@auth_router.delete("/api-keys/{api_key_id}")
async def revoke_api_key(
    request: Request,
    api_key_id: int,
    current_user: User = Depends(get_current_user)
):
    """
    Revoke an API key.
    
    Args:
        api_key_id: ID of the API key to revoke
        current_user: Authenticated user
        
    Returns:
        Success message
    """
    try:
        success = await auth_manager.revoke_api_key(api_key_id, current_user.id)
        
        if not success:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="API key not found"
            )
        
        # Log API key revocation
        await log_audit_event(
            action="api_key_revoked",
            result="success",
            user_id=current_user.id,
            metadata={"api_key_id": api_key_id},
            ip_address=request.client.host if request.client else None,
            user_agent=request.headers.get("user-agent")
        )
        
        logger.info("API key revoked", user_id=current_user.id, api_key_id=api_key_id)
        
        return {"message": "API key revoked successfully"}
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error("API key revocation failed", user_id=current_user.id, api_key_id=api_key_id, error=str(e))
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="API key revocation failed"
        )


@auth_router.post("/logout")
async def logout(
    request: Request,
    current_user: User = Depends(get_current_user)
):
    """
    Logout user (client should discard tokens).
    
    Args:
        current_user: Authenticated user
        
    Returns:
        Success message
    """
    try:
        # Log logout
        await log_audit_event(
            action="logout",
            result="success",
            user_id=current_user.id,
            ip_address=request.client.host if request.client else None,
            user_agent=request.headers.get("user-agent")
        )
        
        logger.info("User logged out", user_id=current_user.id)
        
        return {"message": "Logged out successfully"}
        
    except Exception as e:
        logger.error("Logout failed", user_id=current_user.id, error=str(e))
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Logout failed"
        )
