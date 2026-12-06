"""Test Pexels CDN download with various header configurations."""
import requests

url = "https://videos.pexels.com/video-files/3761657/3761657-sd_540_960_25fps.mp4"

# Test with browser-like GET + Sec-Fetch headers
s = requests.Session()
headers = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/137.0.0.0 Safari/537.36"
    ),
    "Referer": "https://www.pexels.com/",
    "Accept": "*/*",
    "Accept-Language": "en-US,en;q=0.9",
    "Sec-Fetch-Dest": "video",
    "Sec-Fetch-Mode": "no-cors",
    "Sec-Fetch-Site": "same-site",
    "Origin": "https://www.pexels.com",
}

# First visit pexels.com to get cookies
print("Step 1: Visiting pexels.com for cookies...")
try:
    r0 = s.get("https://www.pexels.com/", headers={
        "User-Agent": headers["User-Agent"],
    }, timeout=10)
    print(f"  pexels.com: {r0.status_code}, cookies: {len(s.cookies)}")
except Exception as e:
    print(f"  pexels.com failed: {e}")

# Then try video download
print("\nStep 2: Downloading video...")
r = s.get(url, headers=headers, stream=True, timeout=30)
print(f"  GET status: {r.status_code}")
if r.status_code == 200:
    total = 0
    for chunk in r.iter_content(8192):
        total += len(chunk)
        if total > 50000:
            break
    print(f"  Downloaded {total} bytes (partial, stopped early)")
else:
    print(f"  Failed. CF-RAY: {r.headers.get('CF-RAY')}")
    # Try without Referer
    print("\nStep 3: Trying without Referer...")
    s2 = requests.Session()
    r2 = s2.get(url, headers={"User-Agent": headers["User-Agent"]}, 
                stream=True, timeout=30)
    print(f"  GET status: {r2.status_code}")
    
    # Try with Pexels API key in query param 
    from config import settings
    print("\nStep 4: Trying via Pexels API direct video endpoint...")
    api_h = {"Authorization": settings.PEXELS_API_KEY}
    r3 = s2.get("https://api.pexels.com/videos/videos/3761657", 
                headers=api_h, timeout=15)
    if r3.status_code == 200:
        vdata = r3.json()
        for vf in vdata.get("video_files", []):
            if (vf.get("height") or 0) == 960:
                new_url = vf["link"]
                print(f"  Got fresh URL: {new_url[:80]}...")
                r4 = requests.get(new_url, stream=True, timeout=30)
                print(f"  Fresh URL status: {r4.status_code}")
                if r4.status_code == 200:
                    total = 0
                    for chunk in r4.iter_content(8192):
                        total += len(chunk)
                        if total > 50000:
                            break
                    print(f"  Downloaded {total} bytes (partial)")
                break
    else:
        print(f"  API response: {r3.status_code}")
