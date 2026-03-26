"""
Simple load test script for the rate limiter.

WHY THIS SCRIPT?
    - Quick way to verify rate limiting is working end-to-end
    - Fires concurrent requests and shows which ones were allowed/rejected
    - Doesn't require any external tools (just Python + httpx)
    - Can be run locally or against a deployed instance

USAGE:
    # Against local Docker Compose stack
    python scripts/load_test.py

    # Against a custom URL
    python scripts/load_test.py --url http://staging.example.com --requests 50

OUTPUT:
    Shows a summary of allowed (200) vs rejected (429) requests,
    plus the rate limit headers from the last response.
"""

import argparse
import asyncio
import time

import httpx


async def send_request(
    client: httpx.AsyncClient, url: str, request_num: int
) -> dict:
    """Send a single request and return the result."""
    try:
        response = await client.get(url)
        return {
            "num": request_num,
            "status": response.status_code,
            "limit": response.headers.get("x-ratelimit-limit", "N/A"),
            "remaining": response.headers.get("x-ratelimit-remaining", "N/A"),
            "reset": response.headers.get("x-ratelimit-reset", "N/A"),
            "retry_after": response.headers.get("retry-after"),
        }
    except Exception as e:
        return {"num": request_num, "status": "ERROR", "error": str(e)}


async def run_load_test(url: str, total_requests: int, concurrency: int):
    """
    Fire multiple requests and report results.

    WHY SEMAPHORE?
    - Controls how many requests are in-flight simultaneously
    - Without it, all requests would fire at once (unrealistic)
    - With concurrency=5, at most 5 requests are active at any time
    """
    semaphore = asyncio.Semaphore(concurrency)

    async def controlled_request(client, num):
        async with semaphore:
            return await send_request(client, url, num)

    print(f"\n🚀 Rate Limiter Load Test")
    print(f"   URL: {url}")
    print(f"   Requests: {total_requests}")
    print(f"   Concurrency: {concurrency}")
    print(f"{'─' * 60}")

    async with httpx.AsyncClient(timeout=10.0) as client:
        start = time.monotonic()

        tasks = [
            controlled_request(client, i + 1) for i in range(total_requests)
        ]
        results = await asyncio.gather(*tasks)

        elapsed = time.monotonic() - start

    # ── Summarize Results ────────────────────────────────
    allowed = sum(1 for r in results if r["status"] == 200)
    rejected = sum(1 for r in results if r["status"] == 429)
    errors = sum(1 for r in results if r["status"] == "ERROR")

    print(f"\n📊 Results ({elapsed:.2f}s elapsed)")
    print(f"{'─' * 60}")

    # Show individual results
    for r in results:
        status = r["status"]
        if status == 200:
            icon = "✅"
        elif status == 429:
            icon = "🚫"
        else:
            icon = "❌"

        line = f"   {icon} Request #{r['num']:3d} → {status}"
        if status in (200, 429):
            line += f"  (remaining: {r['remaining']}, reset: {r['reset']}s)"
        if r.get("retry_after"):
            line += f"  [retry after: {r['retry_after']}s]"
        if r.get("error"):
            line += f"  ERROR: {r['error']}"
        print(line)

    # Summary
    print(f"\n{'─' * 60}")
    print(f"   ✅ Allowed:  {allowed}/{total_requests}")
    print(f"   🚫 Rejected: {rejected}/{total_requests}")
    if errors:
        print(f"   ❌ Errors:   {errors}/{total_requests}")
    print(f"   ⏱️  Duration: {elapsed:.2f}s")
    print(f"   📈 RPS:      {total_requests / elapsed:.1f} req/s")
    print()


def main():
    parser = argparse.ArgumentParser(description="Rate Limiter Load Test")
    parser.add_argument(
        "--url",
        default="http://localhost:8000/api/demo",
        help="Target URL (default: http://localhost:8000/api/demo)",
    )
    parser.add_argument(
        "--requests",
        type=int,
        default=20,
        help="Total number of requests to send (default: 20)",
    )
    parser.add_argument(
        "--concurrency",
        type=int,
        default=5,
        help="Max concurrent requests (default: 5)",
    )
    args = parser.parse_args()

    asyncio.run(run_load_test(args.url, args.requests, args.concurrency))


if __name__ == "__main__":
    main()
