import asyncio
import httpx
import time
from config import settings

PEXELS_URL = "https://api.pexels.com/videos/search"
headers = {"Authorization": settings.PEXELS_API_KEY}

async def fetch_one(idx, query):
    params = {"query": query, "size": "medium", "per_page": 25, "orientation": "portrait"}
    start = time.time()
    try:
        async with httpx.AsyncClient() as client:
            r = await client.get(PEXELS_URL, headers=headers, params=params, timeout=30)
            print(f"[{idx}] {query} -> Status {r.status_code} in {time.time() - start:.2f}s")
            return r.status_code
    except Exception as e:
        print(f"[{idx}] {query} -> FAILED in {time.time() - start:.2f}s: {e}")
        return e

async def main():
    queries = [
        "programmer coding on laptop",
        "python programming code on screen",
        "developer using enumerate function",
        "clean code example on monitor",
        "debugging code on terminal",
        "time-saving coding tips dashboard",
        "subscribe to programming channel screen"
    ]
    print("Testing parallel requests...")
    results = await asyncio.gather(*[fetch_one(i, q) for i, q in enumerate(queries)])
    print("All done:", results)

if __name__ == "__main__":
    asyncio.run(main())
