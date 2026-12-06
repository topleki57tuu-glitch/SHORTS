import os
import sys

# Ensure imports work from project root
sys.path.insert(0, os.path.abspath("."))

from core.youtube_publisher import youtube_publisher

def main():
    try:
        service = youtube_publisher._get_service()
        resp = service.search().list(
            part="snippet",
            forMine=True,
            type="video",
            maxResults=10,
            order="date"
        ).execute()

        items = resp.get("items", [])
        if not items:
            print("No videos found on this channel.")
            return

        print(f"Found {len(items)} recent videos:")
        for idx, item in enumerate(items, 1):
            snippet = item.get("snippet", {})
            title = snippet.get("title", "Unknown Title")
            published_at = snippet.get("publishedAt", "Unknown Date")
            video_id = item.get("id", {}).get("videoId", "Unknown ID")
            
            # encode to utf-8 and ignore errors, then decode back to ascii for windows console safety
            safe_title = title.encode('ascii', 'ignore').decode('ascii')
            
            print(f"{idx}. [{published_at}] {safe_title} (https://youtu.be/{video_id})")

    except Exception as e:
        print(f"Error checking YouTube: {e}")

if __name__ == "__main__":
    main()
