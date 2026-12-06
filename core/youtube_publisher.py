"""
YouTube Publisher for AI Shorts Factory
Uploads .mp4 to YouTube as Shorts.

Setup (one-time):
1. Google Cloud Console -> Create project -> Enable YouTube Data API v3.
2. Create OAuth 2.0 Client ID (Desktop app). Download JSON.
3. Save it as `client_secret.json` in project root.
4. First run will open a browser for consent and create `youtube_token.json`.
"""

import pickle
import threading
from pathlib import Path
from config import settings
from core.logger import logger


SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube",
    "https://www.googleapis.com/auth/youtube.force-ssl",  # post comments, manage playlists
    "https://www.googleapis.com/auth/yt-analytics.readonly",
]
CLIENT_SECRET = settings.PROJECT_ROOT / "client_secret.json"
# Per-workspace token cache: lets a second instance (e.g. an English-language
# fork running with `--config .env.en`) authenticate against a different
# YouTube channel without overwriting the primary workspace's credentials.
_WORKSPACE = (getattr(settings, "WORKSPACE_NAME", "default") or "default").strip() or "default"
TOKEN_FILE = settings.PROJECT_ROOT / (
    "youtube_token.pickle" if _WORKSPACE == "default"
    else f"youtube_token.{_WORKSPACE}.pickle"
)


class YouTubePublisher:
    """Upload videos to YouTube as Shorts"""

    def __init__(self):
        # Per-thread service cache. googleapiclient wraps a single httplib2
        # Http object whose connection is NOT thread-safe: two threads
        # (e.g. the dashboard's FastAPI worker calling youtube_stats while
        # the pipeline thread uploads/comments) driving the same connection
        # concurrently corrupt the _ssl C extension -> "Windows fatal
        # exception: access violation" -> silent process death. Giving each
        # thread its own service (its own connection) removes the sharing.
        self._tls = threading.local()
        # Serialize token refresh + pickle write so concurrent first-use
        # from multiple threads can't race on the token file.
        self._build_lock = threading.Lock()

    def _get_service(self):
        svc = getattr(self._tls, "service", None)
        if svc is not None:
            return svc

        from google.auth.transport.requests import Request
        from google_auth_oauthlib.flow import InstalledAppFlow
        from googleapiclient.discovery import build

        if not CLIENT_SECRET.exists():
            raise FileNotFoundError(
                f"Missing {CLIENT_SECRET}. See youtube_publisher.py docstring."
            )

        with self._build_lock:
            creds = None
            if TOKEN_FILE.exists():
                with open(TOKEN_FILE, "rb") as f:
                    creds = pickle.load(f)

            if not creds or not creds.valid:
                if creds and creds.expired and creds.refresh_token:
                    creds.refresh(Request())
                else:
                    flow = InstalledAppFlow.from_client_secrets_file(
                        str(CLIENT_SECRET), SCOPES
                    )
                    creds = flow.run_local_server(port=0)
                with open(TOKEN_FILE, "wb") as f:
                    pickle.dump(creds, f)

        # build() outside the lock: each thread gets its own httplib2 Http.
        svc = build("youtube", "v3", credentials=creds)
        self._tls.service = svc
        return svc

    def upload(
        self,
        video_path: str,
        title: str,
        description: str = "",
        tags: list = None,
        privacy: str = "private",
        thumbnail_path: str = None,
    ) -> str:
        """Upload video, return YouTube video ID."""
        logger.info(f"YouTube: uploading {video_path}")

        # Dry-run short-circuit: copy the file to output/dryrun/ and
        # return a synthetic external_id. EVERYTHING upstream (TTS,
        # compose, fact-check, brand-safe) still runs — this gate is
        # the one-way door we protect. See core/dry_run.py for the
        # full rationale.
        from core.dry_run import is_dry_run, mock_upload
        if is_dry_run():
            return mock_upload(video_path, title=title)

        from googleapiclient.http import MediaFileUpload

        if not Path(video_path).exists():
            raise FileNotFoundError(video_path)

        service = self._get_service()

        # Force Shorts: title/description should include #Shorts
        if "#Shorts" not in title and "#shorts" not in title.lower():
            title = f"{title} #Shorts"

        body = {
            "snippet": {
                "title": title[:100],
                "description": description,
                "tags": tags or [],
                "categoryId": "22",  # People & Blogs
            },
            "status": {
                "privacyStatus": privacy,
                "selfDeclaredMadeForKids": False,
            },
        }

        media = MediaFileUpload(video_path, chunksize=-1, resumable=True, mimetype="video/mp4")
        request = service.videos().insert(part="snippet,status", body=body, media_body=media)

        response = None
        while response is None:
            status, response = request.next_chunk()
            if status:
                logger.info(f"YouTube: upload {int(status.progress() * 100)}%")

        video_id = response["id"]
        logger.info(f"YouTube: uploaded -> https://youtu.be/{video_id}")

        # Optional custom thumbnail (requires verified channel; ignore failure)
        if thumbnail_path and Path(thumbnail_path).exists():
            try:
                service.thumbnails().set(
                    videoId=video_id,
                    media_body=MediaFileUpload(thumbnail_path, mimetype="image/jpeg"),
                ).execute()
                logger.info("YouTube: thumbnail set")
            except Exception as e:
                logger.warning(f"YouTube: thumbnail set failed (channel may not be verified): {e}")

        return video_id

    # ---------- Comments ----------

    def post_comment(self, video_id: str, text: str) -> str | None:
        """Post a top-level comment on a video. Returns comment_id or None."""
        try:
            service = self._get_service()
            body = {
                "snippet": {
                    "videoId": video_id,
                    "topLevelComment": {
                        "snippet": {"textOriginal": text[:9990]}
                    },
                }
            }
            resp = service.commentThreads().insert(part="snippet", body=body).execute()
            cid = resp.get("id")
            logger.info(f"YouTube: posted comment {cid} on {video_id}")
            return cid
        except Exception as e:
            logger.warning(f"YouTube: post_comment failed: {e}")
            return None

    def post_reply(self, parent_id: str, text: str) -> str | None:
        """Reply to an existing comment thread. Returns reply id or None.

        `parent_id` is the commentThread id (what `post_comment` returns).
        Used to seed a thread under our own auto-comment so viewers see
        "1 reply" and are more likely to engage.
        """
        try:
            service = self._get_service()
            body = {
                "snippet": {
                    "parentId": parent_id,
                    "textOriginal": text[:9990],
                }
            }
            resp = service.comments().insert(part="snippet", body=body).execute()
            rid = resp.get("id")
            logger.info(f"YouTube: posted reply {rid} under {parent_id}")
            return rid
        except Exception as e:
            logger.warning(f"YouTube: post_reply failed: {e}")
            return None

    # ---------- Playlists ----------

    def get_or_create_playlist(self, title: str, description: str = "",
                               privacy: str = "public") -> str | None:
        """Find an existing playlist by title, or create one. Returns playlist_id."""
        try:
            service = self._get_service()
            # Search own playlists.
            page = None
            while True:
                resp = service.playlists().list(
                    part="snippet", mine=True, maxResults=50, pageToken=page
                ).execute()
                for it in resp.get("items", []):
                    if (it.get("snippet", {}).get("title") or "").strip() == title.strip():
                        return it["id"]
                page = resp.get("nextPageToken")
                if not page:
                    break
            # Create.
            body = {
                "snippet": {"title": title[:150], "description": description[:5000]},
                "status": {"privacyStatus": privacy},
            }
            resp = service.playlists().insert(part="snippet,status", body=body).execute()
            pid = resp["id"]
            logger.info(f"YouTube: created playlist '{title}' -> {pid}")
            return pid
        except Exception as e:
            logger.warning(f"YouTube: get_or_create_playlist failed: {e}")
            return None

    def find_recent_by_title(self, title: str, *, within_hours: int = 6) -> str | None:
        """Search own uploads for a video whose title starts with `title`.

        Used as an idempotency check: if a publish task crashed between the
        YouTube upload completing and our DB commit, the video is already on
        the channel — re-uploading would create a duplicate. We look it up by
        title (narrowly scoped to the past few hours) and reuse its id.

        Returns video_id or None. Any API failure returns None (caller falls
        back to a fresh upload — better than blocking on the check).
        """
        try:
            from datetime import datetime, timedelta, timezone
            service = self._get_service()
            cutoff = datetime.now(timezone.utc) - timedelta(hours=within_hours)
            # forMine=true restricts to own uploads; q does fuzzy match.
            # NOTE: the Data API rejects publishedAfter together with
            # forMine (400 badRequest), so we order by date and apply the
            # recency cutoff client-side on snippet.publishedAt instead.
            resp = service.search().list(
                part="snippet", forMine=True, q=title[:80],
                type="video", maxResults=5, order="date",
            ).execute()
            needle = title.strip().lower()[:60]
            for it in resp.get("items", []):
                snip = it.get("snippet", {})
                published = snip.get("publishedAt")
                if published:
                    try:
                        when = datetime.fromisoformat(
                            published.replace("Z", "+00:00"))
                        if when < cutoff:
                            continue
                    except ValueError:
                        pass
                t = (snip.get("title") or "").strip().lower()
                # Prefix match on first ~60 chars — tolerates Shorts suffix etc.
                if t.startswith(needle) or needle.startswith(t[:60]):
                    return it["id"]["videoId"]
            return None
        except Exception as e:
            logger.debug(f"YouTube: find_recent_by_title failed: {e}")
            return None

    def update_privacy(self, video_id: str, privacy: str = "unlisted") -> bool:
        """Change a video's privacy status (public|unlisted|private).

        Used by the republish flow to retire the original "dud" before
        re-uploading a repackaged v2 — keeps history without competing with
        the new copy in search.
        """
        try:
            service = self._get_service()
            # status.privacyStatus update requires the existing categoryId in
            # snippet on some clients, but we only patch status here which is
            # supported by `part=status` alone.
            service.videos().update(
                part="status",
                body={"id": video_id, "status": {"privacyStatus": privacy}},
            ).execute()
            logger.info(f"YouTube: privacy of {video_id} -> {privacy}")
            return True
        except Exception as e:
            logger.warning(f"YouTube: update_privacy failed for {video_id}: {e}")
            return False

    def set_thumbnail(self, video_id: str, thumbnail_path: str) -> bool:
        """Replace the custom thumbnail of an already-published video. Used by
        the thumbnail-re-roll job when CTR underperforms. Requires verified
        channel (same as initial upload)."""
        try:
            from googleapiclient.http import MediaFileUpload
            if not Path(thumbnail_path).exists():
                logger.debug(f"YouTube: thumbnail not found at {thumbnail_path}")
                return False
            service = self._get_service()
            service.thumbnails().set(
                videoId=video_id,
                media_body=MediaFileUpload(thumbnail_path, mimetype="image/jpeg"),
            ).execute()
            logger.info(f"YouTube: thumbnail replaced for {video_id} ({thumbnail_path})")
            return True
        except Exception as e:
            logger.warning(f"YouTube: set_thumbnail failed for {video_id}: {e}")
            return False

    def upload_captions(
        self,
        video_id: str,
        srt_path: str,
        *,
        language: str = "ru",
        name: str = "",
        is_draft: bool = False,
    ) -> str | None:
        """Upload an SRT caption track for `video_id`. Returns caption_id or None.

        YouTube auto-translates uploaded captions into all supported languages
        on the watch page, which is a sizeable foreign-reach lift for free.
        """
        try:
            from googleapiclient.http import MediaFileUpload
            if not Path(srt_path).exists():
                logger.debug(f"YouTube: SRT not found at {srt_path}")
                return None
            service = self._get_service()
            body = {
                "snippet": {
                    "videoId": video_id,
                    "language": language,
                    "name": name or "",
                    "isDraft": bool(is_draft),
                }
            }
            media = MediaFileUpload(srt_path, mimetype="application/octet-stream")
            resp = service.captions().insert(part="snippet", body=body, media_body=media).execute()
            cid = resp.get("id")
            logger.info(f"YouTube: captions uploaded ({language}) for {video_id} -> {cid}")
            return cid
        except Exception as e:
            logger.warning(f"YouTube: upload_captions failed: {e}")
            return None

    def add_to_playlist(self, playlist_id: str, video_id: str) -> bool:
        try:
            service = self._get_service()
            body = {
                "snippet": {
                    "playlistId": playlist_id,
                    "resourceId": {"kind": "youtube#video", "videoId": video_id},
                }
            }
            service.playlistItems().insert(part="snippet", body=body).execute()
            logger.info(f"YouTube: added {video_id} to playlist {playlist_id}")
            return True
        except Exception as e:
            logger.warning(f"YouTube: add_to_playlist failed: {e}")
            return False


youtube_publisher = YouTubePublisher()
