import hmac

from passlib.context import CryptContext
from apiflask import HTTPTokenAuth
from app.core.config import Config

# Password hashing
pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")

# Token authentication
token_auth = HTTPTokenAuth(scheme='Bearer')

def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Verify a password against its hash."""
    return pwd_context.verify(plain_password, hashed_password)

def get_password_hash(password: str) -> str:
    """Generate password hash."""
    return pwd_context.hash(password)

def verify_token(token):
    """Verify the token against the configured secret key."""
    return bool(token) and bool(Config.SECRET_KEY) and hmac.compare_digest(str(token), str(Config.SECRET_KEY))

token_auth.verify_token(verify_token) 