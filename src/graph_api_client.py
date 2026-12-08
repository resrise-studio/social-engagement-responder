"""Centralised Meta Instagram Graph API client for zero‑Playwright publishing.

Responsibilities
----------------
* Create media objects (`/({ig-user-id})/media`) with a **public** image/video URL.
* Immediately publish (`/({ig-user-id})/media_publish`) – Instagram does not support
  `scheduled_at` on this endpoint, so we rely on a local scheduler with jitter.
* Poll media status until `FINISHED` (via `GET /{media-id}?fields=status_code`).
* Offer a thin wrapper so the rest of the codebase (`swarm_orchestrator`,
  `run_daily_automation`) stays agnostic of HTTP details.

Environment variables (loaded from ``.env``)
--------------------------------------------
* ``GRAPH_API_VERSION``          – default ``v27.0``
* ``CLOUDINARY_CLOUD_NAME``, ``CLOUDINARY_API_KEY``, ``CLOUDINARY_API_SECRET``
* Per‑account: ``IG_ID_<HANDLE>`` and ``IG_TOKEN_<HANDLE>``
  (e.g. ``IG_ID_brand_alpha``, ``IG_TOKEN_brand_alpha``)

The client reads one account's credentials at a time via
``GraphAPIClient(account_handle)`` so that token rotation / per‑account
rate‑limit handling is explicit.
"""

import os
import time
import json
import base64
import logging
from datetime import datetime, timezone, timedelta
from typing import Any, Dict, List, Optional

import requests
from pathlib import Path

# --------------------------------------------------------------------------- #
#                         Logging & helpers                                 #
# --------------------------------------------------------------------------- #

log = logging.getLogger("graph_api_client")
log.setLevel(logging.INFO)
_handler = logging.StreamHandler()
_formatter = logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s")
_handler.setFormatter(_formatter)
log.addHandler(_handler)


def _env(name: str, default: str = "") -> str:
    """Read an env var, returning *default* when missing (keeps callers simple)."""
    return os.getenv(name, default)


def _now_iso() -> str:
    """Return current UTC ISO‑8601 string with +00:00 suffix (what Meta expects)."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")


# --------------------------------------------------------------------------- #
#                         Cloudinary upload helper                            #
# --------------------------------------------------------------------------- #

def upload_to_cloudinary(
    file_path: str,
    public_id: Optional[str] = None,
) -> Dict[str, str]:
    """Upload a local image/video to Cloudinary and return the **public URL**.

    Uses Cloudinary's unsigned upload endpoint (``/v1_1/{cloud_name}/image/upload``)
    with an upload preset. The preset must allow unsigned uploads — create it
    in your Cloudinary console under Settings → Upload → Upload presets.

    Parameters
    ----------
    file_path: str
        Absolute path to the file on disk (must be readable by the process).
    public_id: str, optional
        Desired Cloudinary public_id. If omitted a deterministic id based on
        the original filename + timestamp is used.

    Returns
    -------
    dict with keys ``url`` (public CDN URL) and ``secure_url`` (HTTPS URL
    that Instagram's Graph API can fetch).
    """
    cloud_name = _env("CLOUDINARY_CLOUD_NAME")
    api_key = _env("CLOUDINARY_API_KEY")
    api_secret = _env("CLOUDINARY_API_SECRET")

    if not all([cloud_name, api_key, api_secret]):
        raise RuntimeError(
            "Cloudinary credentials not set in environment variables "
            "(CLOUDINARY_CLOUD_NAME, CLOUDINARY_API_KEY, CLOUDINARY_API_SECRET)."
        )

    fname = Path(file_path).name
    if public_id is None:
        stem = Path(file_path).stem
        public_id = f"resrise_{stem}_{int(time.time())}"

    suffix = Path(file_path).suffix.lstrip(".").lower()
    is_video = suffix in {"mp4", "mov", "avi", "mkv", "webm"}
    resource_type = "video" if is_video else "image"
    mime_prefix = "video" if is_video else "image"

    # Cloudinary signed upload (requires no preset; uses CLOUDINARY_API_KEY + CLOUDINARY_API_SECRET)
    import hashlib

    timestamp = str(int(time.time()))
    params_to_sign = f"folder=resrise&public_id={public_id}&timestamp={timestamp}{api_secret}"
    signature = hashlib.sha1(params_to_sign.encode("utf-8")).hexdigest()

    url = f"https://api.cloudinary.com/v1_1/{cloud_name}/{resource_type}/upload"
    payload = {
        "api_key": api_key,
        "timestamp": timestamp,
        "signature": signature,
        "folder": "resrise",
        "public_id": public_id,
    }
    with open(file_path, "rb") as f:
        r = requests.post(url, data=payload, files={"file": (fname, f)}, timeout=120)
    try:
        r.raise_for_status()
    except requests.HTTPError:
        log.error(f"Cloudinary upload failed: {r.status_code} {r.text[:500]}")
        raise

    result = r.json()
    secure_url = result.get("secure_url")
    if not secure_url:
        raise RuntimeError(f"Cloudinary upload returned no secure_url: {result}")

    log.info(
        f"[graph_api_client] Uploaded {file_path} → Cloudinary: {secure_url}"
    )
    return {"url": secure_url, "secure_url": secure_url}


# --------------------------------------------------------------------------- #
#                           GraphAPIClient class                              #
# --------------------------------------------------------------------------- #


class GraphAPIClient:
    """Thin wrapper around the Instagram Graph API for the five Resrise accounts.

    Each instance is bound to a single Instagram business account so that
    token / rate‑limit handling is explicit.
    """

    # ------------------------------------------------------------------ #
    #   Initialisation                                                   #
    # ------------------------------------------------------------------ #

    def __init__(self, account_handle: str):
        """Bind the client to one account.

        Parameters
        ----------
        account_handle: str
            One of the handles defined in ``scripts/accounts_config.json``,
            e.g. ``"brand_alpha"``.
        """
        self.handle = account_handle.lower()
        self._load_credentials()
        self.base = f"https://graph.facebook.com/{_env('GRAPH_API_VERSION', 'v27.0')}"
        self.session = requests.Session()
        self.session.params.update({"access_token": self.access_token})

    # ------------------------------------------------------------------ #
    #   Credential loading                                               #
    # ------------------------------------------------------------------ #

    def _load_credentials(self) -> None:
        """Pull IG_ID_<handle> and IG_TOKEN_<handle> from the .env file."""

        id_key = f"IG_ID_{self.handle.upper()}"
        tok_key = f"IG_TOKEN_{self.handle.upper()}"

        self.ig_user_id = _env(id_key, "")
        self.access_token = _env(tok_key, "")

        if not self.ig_user_id or not self.access_token:
            raise RuntimeError(
                f"Missing IG credentials for @{self.handle} in .env. "
                f"Expected keys: {id_key}, {tok_key}"
            )

    # ------------------------------------------------------------------ #
    #   Media creation (image / video)                                   #
    # ------------------------------------------------------------------ #

    def create_media(
        self,
        caption: str,
        media_url: str,  # already a public HTTP(S) URL – e.g. Cloudinary URL
        thumbnail_url: Optional[str] = None,
        *,
        is_video: bool = False,
        is_carousel_item: bool = False,
        location_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Post ``/({ig-user-id})/media`` and return the JSON response."""
        endpoint = f"{self.ig_user_id}/media"
        payload: Dict[str, Any] = {}
        if is_video:
            payload["media_type"] = "REELS" if not is_carousel_item else "VIDEO"
            payload["video_url"] = media_url
            if not is_carousel_item:
                payload["share_to_feed"] = "true"
        else:
            payload["image_url"] = media_url

        if is_carousel_item:
            payload["is_carousel_item"] = "true"
        elif caption:
            payload["caption"] = caption

        if location_id and not is_carousel_item:
            payload["location_id"] = location_id
        if thumbnail_url:
            payload["thumbnail_url"] = thumbnail_url

        url = f"{self.base}/{endpoint}"
        r = self.session.post(url, data=payload, timeout=30)
        r.raise_for_status()
        data = r.json()
        log.info(f"[GraphAPIClient] Created media {data.get('id')} for @{self.handle}")
        return data

    def create_carousel_container(
        self,
        children_ids: List[str],
        caption: str,
        location_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Create a CAROUSEL container from child media IDs."""
        endpoint = f"{self.ig_user_id}/media"
        payload: Dict[str, Any] = {
            "media_type": "CAROUSEL",
            "children": ",".join(children_ids),
            "caption": caption,
        }
        if location_id:
            payload["location_id"] = location_id
        url = f"{self.base}/{endpoint}"
        r = self.session.post(url, data=payload, timeout=30)
        r.raise_for_status()
        data = r.json()
        log.info(f"[GraphAPIClient] Created carousel container {data.get('id')} for @{self.handle}")
        return data

    def publish_carousel(
        self,
        media_paths: List[str],
        caption: str,
        location_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Upload 2-10 images/videos to Cloudinary, create child containers, and publish carousel."""
        children_ids: List[str] = []
        for path in media_paths[:10]:
            is_vid = Path(path).suffix.lstrip(".").lower() in {"mp4", "mov", "avi", "mkv", "webm"}
            cloud = upload_to_cloudinary(path)
            child = self.create_media(
                caption="",
                media_url=cloud["secure_url"],
                is_video=is_vid,
                is_carousel_item=True,
            )
            cid = child.get("id")
            if cid:
                self.get_media_status(cid, poll_interval=4.0, max_tries=15)
                children_ids.append(cid)
        if not children_ids:
            raise RuntimeError("No carousel child media IDs created")
        container = self.create_carousel_container(children_ids, caption=caption, location_id=location_id)
        container_id = container.get("id")
        if not container_id:
            raise RuntimeError(f"Carousel container missing id: {container}")
        self.get_media_status(container_id, poll_interval=4.0, max_tries=15)
        return self.publish_media(container_id)

    # ------------------------------------------------------------------ #
    #   Media publishing (immediate)                                      #
    # ------------------------------------------------------------------ #

    def publish_media(self, media_id: str) -> Dict[str, Any]:
        """Immediately publish a previously created media object.

        Instagram's ``/({ig-user-id})/media_publish`` endpoint does **not**
        support a ``scheduled_at`` parameter – it publishes right away.
        """
        endpoint = f"{self.ig_user_id}/media_publish"
        payload = {"creation_id": media_id}
        url = f"{self.base}/{endpoint}"
        r = self.session.post(url, data=payload, timeout=30)
        r.raise_for_status()
        data = r.json()
        log.info(f"[GraphAPIClient] Published media {media_id} for @{self.handle}")
        return data

    # ------------------------------------------------------------------ #
    #   Media status polling                                             #
    # ------------------------------------------------------------------ #

    def get_media_status(self, media_id: str, poll_interval: float = 5.0, max_tries: int = 24) -> Dict[str, Any]:
        """Poll ``GET /{media-id}?fields=status_code`` until status is FINISHED.

        Parameters
        ----------
        media_id: str
            The media ID returned by ``create_media``.
        poll_interval: float
            Seconds between polls (default 5s).
        max_tries: int
            Maximum number of poll attempts (≈ 2min 20s total wait).

        Returns
        -------
        dict with keys ``status_code`` (e.g. ``"FINISHED"``, ``"ERROR"``) and
        the raw API response.
        """
        endpoint = media_id
        params = {"fields": "status_code"}
        url = f"{self.base}/{endpoint}"
        for attempt in range(1, max_tries + 1):
            r = self.session.get(url, params=params, timeout=15)
            r.raise_for_status()
            data = r.json()
            status = data.get("status_code", "UNKNOWN")
            log.info(
                f"[GraphAPIClient] media {media_id} status (try {attempt}/{max_tries}): {status}"
            )
            if status in ("FINISHED", "ERROR", "LIMITED_INTERRUPTION"):
                return {"status_code": status, "response": data}
            time.sleep(poll_interval)
        # Exhausted retries – return the last known status
        return {"status_code": "TIMEOUT", "response": {}}

    # ------------------------------------------------------------------ #
    #   Convenience: full create‑→‑publish‑→‑poll pipeline                  #
    # ------------------------------------------------------------------ #

    def schedule_and_publish(
        self,
        caption: str,
        media_path: str,
        *,
        immediate: bool = True,
    ) -> Dict[str, Any]:
        """End‑to‑end helper used by the swarm orchestrator.

        If ``immediate`` is True (the default) we:
          1. Upload the file to Cloudinary → get a public ``media_url``.
          2. ``create_media`` → receive a media ID.
          3. ``publish_media`` → Instagram publishes immediately.
          4. ``get_media_status`` → poll until FINISHED (logged only).

        If ``immediate`` is False the caller can later call ``publish_media``
        manually after a desired delay.

        Returns the final API response from the publish call.
        """
        # 1️⃣ Upload to Cloudinary (or use an existing public URL)
        is_vid = Path(media_path).suffix.lstrip(".").lower() in {"mp4", "mov", "avi", "mkv", "webm"}
        cloud = upload_to_cloudinary(media_path)
        media_url = cloud["secure_url"]
        log.info(f"[GraphAPIClient] Using media URL: {media_url}")

        # 2️⃣ Create the media object
        create_resp = self.create_media(caption=caption, media_url=media_url, is_video=is_vid)
        media_id = create_resp.get("id")
        if not media_id:
            raise RuntimeError(f"create_media did not return an id: {create_resp}")

        # 3️⃣ Poll until FINISHED before publishing (required by Meta Graph API for Reels/Videos)
        status = self.get_media_status(media_id=media_id, poll_interval=5.0, max_tries=24)
        log.info(f"[GraphAPIClient] Container {media_id} status: {status['status_code']}")
        if status["status_code"] == "ERROR":
            raise RuntimeError(f"Meta Graph API media processing failed: {status}")

        # 4️⃣ Publish immediately
        publish_resp = self.publish_media(media_id=media_id)
        return publish_resp

# --------------------------------------------------------------------------- #
#                           Module‑level shortcut                           #
# --------------------------------------------------------------------------- #

def get_client(handle: str) -> GraphAPIClient:
    """Factory – returns a GraphAPIClient bound to *handle*."""
    return GraphAPIClient(handle)
