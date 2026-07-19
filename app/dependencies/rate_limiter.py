import redis.asyncio as redis
from fastapi import Request, HTTPException, status
from loguru import logger
from app.core.config import settings

# Initialize async Redis client using connection pool
# Note: we use connection pool to manage connections safely under high concurrent requests
redis_pool = redis.ConnectionPool.from_url(settings.REDIS_URL, decode_responses=True)
redis_client = redis.Redis(connection_pool=redis_pool)


async def check_rate_limit(request: Request) -> None:
    """
    Dependency that enforces rate limits.
    If the limit is exceeded, raises HTTP 429.
    Tracks requests by user_id if logged in, or client IP otherwise.
    """
    # 1. Identify Client
    client_identifier = None
    
    # Check if authorization header contains identifier or user injected in state
    user = getattr(request.state, "user", None)
    if user:
        client_identifier = f"user:{user.id}"
    else:
        client_identifier = f"ip:{request.client.host}" if request.client else "ip:unknown"

    key = f"rate_limit:{client_identifier}"
    limit = settings.RATE_LIMIT_PER_MINUTE

    try:
        # 2. Query and increment Redis count
        current_count = await redis_client.get(key)
        
        if current_count and int(current_count) >= limit:
            logger.bind(category="security").warning(
                f"Rate limit hit! Client: {client_identifier} | Limit: {limit}/min"
            )
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Too many requests. Please slow down."
            )

        # 3. Pipeline execution to increment count and set TTL atomically
        async with redis_client.pipeline(transaction=True) as pipe:
            await pipe.incr(key)
            await pipe.expire(key, 60)
            await pipe.execute()

    except redis.RedisError as e:
        # Graceful degradation: if Redis fails, do not block users from utilizing the service,
        # but log the incident so operators can investigate.
        logger.bind(category="errors").error(
            f"Redis rate limiter failed, falling back to bypass. Error: {str(e)}"
        )
