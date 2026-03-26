"""
Client identification utilities.

WHY IS CLIENT IDENTIFICATION IMPORTANT?
    Rate limiting is useless if we can't correctly identify WHO is making the request.
    Mis-identifying clients leads to:
    - Rate limiting ALL users as one (if everyone maps to the same key)
    - Letting attackers bypass limits (by spoofing identifiers)
    - Accidentally blocking legitimate users behind shared IPs (NAT/proxies)

IDENTIFICATION STRATEGIES:
    1. IP Address (default):   Simple, works for most cases
    2. API Key (header):       Best for authenticated APIs
    3. Custom header:          For service-to-service calls
    4. Combination:            IP + path for different limits per endpoint

X-FORWARDED-FOR HANDLING:
    When your app is behind a reverse proxy (Nginx, AWS ALB, Cloudflare):
    
    Client (1.2.3.4) → Proxy (10.0.0.1) → App
    
    The app sees `request.client.host = 10.0.0.1` (the proxy's IP, not the client's).
    The proxy adds `X-Forwarded-For: 1.2.3.4` header with the real client IP.
    
    BUT attackers can SPOOF this header:
        X-Forwarded-For: fake_ip, real_ip
    
    SOLUTION: Only trust X-Forwarded-For if the immediate sender is a known/trusted proxy.
    We check against a configured list of trusted proxy CIDRs.
"""

import ipaddress

from starlette.requests import Request

from app.config import get_settings


def _is_trusted_proxy(ip: str, trusted_proxies: list[str]) -> bool:
    """
    Check if an IP address belongs to a trusted proxy network.

    WHY CIDR MATCHING?
    Proxies can have dynamic IPs within a range (e.g., AWS ALB uses 10.0.0.0/8).
    Matching against CIDRs instead of exact IPs handles this correctly.
    """
    try:
        client_ip = ipaddress.ip_address(ip)
        for proxy_cidr in trusted_proxies:
            try:
                network = ipaddress.ip_network(proxy_cidr, strict=False)
                if client_ip in network:
                    return True
            except ValueError:
                # If the proxy string is a plain IP (not CIDR), compare directly
                if ip == proxy_cidr:
                    return True
    except ValueError:
        # Invalid IP format — not trusted
        return False
    return False


def get_client_ip(request: Request) -> str:
    """
    Extract the real client IP from the request.

    PRIORITY ORDER:
    1. If the immediate connection is from a trusted proxy,
       use the LAST untrusted IP in X-Forwarded-For (rightmost non-proxy IP).
       WHY RIGHTMOST? Because proxies append to the end — the leftmost value
       is set by the client and can be spoofed.
    2. If X-Forwarded-For is absent or the sender is untrusted, use the direct IP.
    3. Fallback to "unknown" (should never happen in practice).

    SECURITY:
    We NEVER blindly trust X-Forwarded-For. Only when the direct connection
    comes from a known proxy do we read the header.
    """
    settings = get_settings()
    trusted = settings.trusted_proxy_list

    # Direct connection IP (TCP level — cannot be spoofed)
    client_host = request.client.host if request.client else "unknown"

    # Only check X-Forwarded-For if the DIRECT connection is from a trusted proxy
    if _is_trusted_proxy(client_host, trusted):
        forwarded_for = request.headers.get("x-forwarded-for", "")
        if forwarded_for:
            # X-Forwarded-For: client, proxy1, proxy2
            # Split and walk from RIGHT to LEFT, skipping trusted proxies
            ips = [ip.strip() for ip in forwarded_for.split(",")]
            for ip in reversed(ips):
                if not _is_trusted_proxy(ip, trusted):
                    return ip
            # All IPs in the chain are trusted — use the leftmost
            return ips[0]

    return client_host


def get_rate_limit_key(request: Request) -> str:
    """
    Build the Redis key for rate limiting this request.

    KEY STRUCTURE: "rl:{identifier}"
    
    WHY PREFIX WITH "rl:"?
    - Redis is often shared with other parts of the app
    - Prefixing prevents key collisions (e.g., "rl:192.168.1.1" vs "session:192.168.1.1")
    - Makes it easy to find/delete all rate limit keys: `SCAN MATCH rl:*`

    FUTURE EXTENSION POINTS:
    - Add API key: "rl:apikey:{key}"
    - Add path: "rl:{ip}:{path}" for per-endpoint limits
    - Add tier: "rl:{tier}:{ip}" for tiered pricing
    """
    # Check for API key header first (more specific identifier)
    api_key = request.headers.get("x-api-key")
    if api_key:
        return f"rl:apikey:{api_key}"

    # Fall back to IP-based identification
    client_ip = get_client_ip(request)
    return f"rl:ip:{client_ip}"
