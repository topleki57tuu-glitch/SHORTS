import requests
import sys

def check_url(url):
    print(f"Testing {url}...")
    try:
        r = requests.get(url, timeout=5)
        print(f"SUCCESS: {url} returned status {r.status_code}")
        return True
    except Exception as e:
        print(f"FAILED: {url} error: {e}")
        return False

if __name__ == "__main__":
    urls = [
        "https://www.google.com",
        "https://api.pexels.com/videos/search?query=test",
        "https://pixabay.com/api/videos/"
    ]
    for url in urls:
        check_url(url)
