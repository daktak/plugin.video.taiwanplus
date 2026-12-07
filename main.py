"""TaiwanPlus video plugin for Kodi.

Browse, search and play TaiwanPlus (Taiwan Plus) videos.

Mirrors the backend behaviour of the official Android client (com.tw.taiwanplus,
TaiwanPlus v1.0.46):

  * Content API: https://cmsapi.taiwanplus.com/
  * Web base:    https://www.taiwanplus.com/
  * Images:       https://prod-img.taiwanplus.com/
  * Playback:     Brightcove Edge API (https://edge.api.brightcove.com/playback/v1)

Resolve paths (after the plugin prefix):

  "" / "browse"                          -> root listing (live + categories)
  "browse/category/<id>"                 -> VODs inside a category
  "browse/program/<id>"                  -> VODs of a program
  "browse/program/<id>/season/<sid>"    -> VODs of a season
  "search"                               -> popular searches
  "search/<keyword>"                     -> search results
  "play/<vodId>"                         -> play a VOD
  "play/live"                            -> play the live channel
"""

import base64
import json
import os
import re
import time
import urllib.parse
import urllib.request
import uuid

import xbmc
import xbmcaddon
import xbmcgui
import xbmcplugin
import xbmcvfs

try:
    from Crypto.Cipher import AES          # pycryptodome
except Exception:  # pragma: no cover
    try:
        from Cryptodome.Cipher import AES  # pycryptodomex
    except Exception:
        AES = None

ADDON_ID = "plugin.video.taiwanplus"
RESOLVE_PREFIX = "plugin://plugin.video.taiwanplus/"

ADDON = xbmcaddon.Addon(ADDON_ID)

API_BASE = "https://cmsapi.taiwanplus.com/"
IMAGE_BASE = "https://prod-img.taiwanplus.com/"
WEB_BASE = "https://www.taiwanplus.com/"
BRIGHTCOVE_BASE = "https://edge.api.brightcove.com/playback/v1/"
BRIGHTCOVE_ACCOUNT_ID = "6282251407001"
BRIGHTCOVE_POLICY = (
    "BCpkADawqM1hhFrsYBsPZF7s7C1mjfOqTFzocr--V36DU9sHyBXkT6bD-H7F1hp4b48tzzGI-XRjSXKzL4fGVS76wr"
    "Mt50HUmZbMcaPodElW8XmhQSi074wmn384Fh7Mh2lEDzV7vKTIYnY0x2eOp92o4IJsBIQpT9_w5Q"
)
AUTH_HASH = ADDON.getSetting("auth_hash")
ACCESS_TOKEN = ADDON.getSetting("access_token")

# ---- Auth hash construction (reverse-engineered from the official app) ----
PACKAGE_NAME = "com.tw.taiwanplus"
PREFERRED_RESOLUTION_SETTING = "preferred_resolution"
PREFERRED_RESOLUTION_DEFAULT = "auto"
PREFERRED_RESOLUTIONS = ("auto", "360p", "540p", "720p", "1080p", "max")
AES_KEY = b"hbHng5BdV9urtepKZPMynFrBVt98NkCk"   # UTF-8, AES-256 key
AES_IV = b"4bue3paq7Ukg"                         # UTF-8, 12-byte GCM nonce
AES_TAG_BITS = 128
AES_TRANSFORMATION = "AES/GCM/NoPadding"
DEVICE_ID_SETTING = "device_id"

CATEGORY_TYPE_PROGRAM = 2
CATEGORY_TYPE_NEWS = 0
PAGE_SIZE = 20
CONTENT_TYPE_VOD = 1

TYPE_VOD = 1
TYPE_BREAKING_NEWS = 2
TYPE_PRESS = 3
TYPE_LIVE_UPDATE = 4
TYPE_SPECIAL_PAGE = 5

LIVE_PATH = "live"

# The auth endpoint rejects browser user agents ("9801 Invalid client auth hash
# content"). It expects the official Android client's user-agent format.
USER_AGENT = (
    "TaiwanPlus/1.0.46 (Android/14; sdk_gphone64_x86_64; "
    "sdk_gphone64_x86_64; Release)"
)
ACCEPT_LANGUAGE = "zh-TW, zh;q=0.9, en-US;q=0.8, en;q=0.7"
CLIENT_PLATFORM = "Android"
CLIENT_ID = ""
TIMEOUT = 30


class TaiwanPlus:

    def __init__(self):
        self.token = None
        self._device_id = None

    # ------------------------------------------------------------------ #
    # Kodi plugin API                                                     #
    # ------------------------------------------------------------------ #

    def _dispatch(self, url):
        path = url
        if path.startswith(RESOLVE_PREFIX):
            path = path[len(RESOLVE_PREFIX):]
        path = path.split("?", 1)[0].split("#", 1)[0].lstrip("/")
        self.log("resolve: %s" % path)

        if path == "" or path == "browse":
            return self._root()
        if path == "search":
            return self._search_keyword_prompt()
        if path.startswith("search/"):
            keyword = urllib.parse.unquote(path[len("search/"):])
            return self._search(keyword if keyword else None)
        if path.startswith("play/"):
            target = path[len("play/"):]
            if target == LIVE_PATH:
                return self._play_live()
            if target:
                return self._play_vod(target)
            return []
        if path.startswith("browse/"):
            return self._browse(path[len("browse/"):])
        return self._root()

    # ------------------------------------------------------------------ #
    # HTTP helpers                                                        #
    # ------------------------------------------------------------------ #

    def log(self, message, level=xbmc.LOGINFO):
        xbmc.log("[TaiwanPlus] %s" % message, level)

    def get_token(self):
        if self.token:
            return self.token
        if ACCESS_TOKEN:
            self.token = ACCESS_TOKEN
            return self.token
        data = self._request_json("auth/token", method="POST", form=True, payload={"hash": self.auth_hash()})
        token = None
        if isinstance(data, dict):
            token = data.get("data")
            if not data.get("success") and not token:
                self.log("auth token error: %s %s" % (data.get("code"), data.get("message")), xbmc.LOGWARNING)
        if token:
            self.token = token
        return self.token

    # ------------------------------------------------------------------ #
    # Auth hash generation (AES/GCM, reverse-engineered from the app)     #
    # ------------------------------------------------------------------ #

    def auth_hash(self):
        # Explicit override wins (e.g. captured hash from the official app).
        if AUTH_HASH:
            return AUTH_HASH
        return aescrypt_encrypt("%s:%s" % (self.device_id(), PACKAGE_NAME))

    def device_id(self):
        # Official app uses Settings.Secure.ANDROID_ID; here we generate a
        # stable random id once and persist it as a Kodi addon setting.
        if self._device_id:
            return self._device_id
        try:
            existing = ADDON.getSetting(DEVICE_ID_SETTING)
        except Exception:
            existing = ""
        if existing:
            self._device_id = existing
            return self._device_id
        generated = uuid.uuid4().hex
        try:
            ADDON.setSetting(DEVICE_ID_SETTING, generated)
        except Exception:
            pass
        self._device_id = generated
        return self._device_id

    def _headers(self):
        headers = {
            "Accept": "application/json",
            "Accept-Language": ACCEPT_LANGUAGE,
            "Referer": WEB_BASE,
            "Connection": "keep-alive",
            "User-Agent": USER_AGENT,
            "Platform": CLIENT_PLATFORM,
            "ClientID": self.device_id() or CLIENT_ID,
        }
        token = ACCESS_TOKEN or self.token
        if token:
            headers["Token"] = token
        return headers

    def _request_json(self, path, method="GET", payload=None, form=False, raw_data=None, content_type=None, extra_headers=None):
        is_external = path.startswith("http://") or path.startswith("https://")
        url = path if is_external else API_BASE + path
        data = raw_data
        # Authenticate before content requests (never for auth/token itself).
        if not is_external and path != "auth/token":
            self.get_token()
        if is_external:
            headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
        else:
            headers = self._headers()
        if payload is not None:
            if form:
                data = urllib.parse.urlencode(payload).encode("utf-8")
                content_type = content_type or "application/x-www-form-urlencoded"
            else:
                data = json.dumps(payload).encode("utf-8")
                content_type = content_type or "application/json"
        if data is not None and content_type is None:
            content_type = "application/json"
        if data is not None and content_type is not None:
            headers["Content-Type"] = content_type
        if extra_headers:
            headers.update(extra_headers)
        request = urllib.request.Request(url, data=data, headers=headers, method=method)
        self.log("API %s %s" % (method, path))
        started = time.monotonic()
        try:
            with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
                body = response.read()
                status = getattr(response, "status", None)
        except Exception as exc:
            self.log(
                "API %s %s failed after %.2fs: %s" % (method, path, time.monotonic() - started, exc),
                xbmc.LOGWARNING,
            )
            raise
        raw = body.decode("utf-8")
        self.log(
            "API %s %s -> %s (%d bytes) in %.2fs"
            % (method, path, status, len(body), time.monotonic() - started)
        )
        if not raw:
            return {}
        return json.loads(raw)

    # ------------------------------------------------------------------ #
    # Brightcove playback                                                  #
    # ------------------------------------------------------------------ #

    def _brightcove_stream_url(self, video_id):
        result = self._brightcove_stream_url_and_subtitles(video_id)
        return result[0] if result else None

    def _brightcove_stream_url_and_subtitles(self, video_id):
        started = time.monotonic()
        self.log("Brightcove: requesting playback info for video %s" % video_id)
        path = BRIGHTCOVE_BASE + "accounts/%s/videos/%s" % (BRIGHTCOVE_ACCOUNT_ID, video_id)
        data = self._request_json(path, method="GET", extra_headers={"BCOV-POLICY": BRIGHTCOVE_POLICY})
        entries = data if isinstance(data, list) else ([data] if isinstance(data, dict) else [])
        hls_urls = []
        subtitles = []
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            subtitles.extend(self._brightcove_text_tracks(entry))
            sources = entry.get("sources")
            if not isinstance(sources, list):
                source = entry.get("source")
                sources = [source] if isinstance(source, dict) else []
            for source in sources:
                if not isinstance(source, dict):
                    continue
                mime_type = str(source.get("mimeType") or source.get("mime_type") or source.get("type") or "")
                urls = []
                inner = source.get("sources")
                if isinstance(inner, list):
                    for item in inner:
                        if isinstance(item, dict) and (item.get("url") or item.get("src")):
                            urls.append(item.get("url") or item.get("src"))
                if source.get("url") or source.get("src"):
                    urls.append(source.get("url") or source.get("src"))
                mime = mime_type.lower()
                # Only HLS sources are eligible; DASH is ignored by this Kodi playback path.
                if "dash" in mime or any(urllib.parse.urlparse(str(u)).path.lower().endswith(".mpd") for u in urls):
                    continue
                if "mpegurl" in mime or "hls" in mime or any(urllib.parse.urlparse(str(u)).path.lower().endswith(".m3u8") for u in urls):
                    hls_urls.extend(str(u) for u in urls if u)
        if not hls_urls:
            self.log(
                "Brightcove: no HLS source for video %s after %.2fs" % (video_id, time.monotonic() - started),
                xbmc.LOGWARNING,
            )
            return None
        master_url = hls_urls[0]
        self.log("Brightcove: master playlist %s" % master_url)
        master_text = self._fetch_text(master_url)
        subtitles.extend(self._hls_subtitles(master_url, master_text))
        preferred = self._preferred_resolution()
        direct_play = not self._inputstream_available()
        url = self._choose_resolution_variant(master_url, preferred, master_text=master_text, direct_play=direct_play)
        if direct_play and url != master_url:
            url = self._write_direct_play_playlist(master_url, master_text, url)
        self.log(
            "Brightcove: selected %s (preferred=%s, %s, %d subtitle(s)) in %.2fs"
            % (
                url,
                preferred,
                "direct play" if direct_play else "inputstream.adaptive",
                len(self._merge_subtitles(subtitles)),
                time.monotonic() - started,
            )
        )
        return url, self._merge_subtitles(subtitles)

    def _fetch_text(self, url):
        started = time.monotonic()
        try:
            request = urllib.request.Request(
                url,
                headers={"Accept": "application/vnd.apple.mpegurl", "User-Agent": USER_AGENT, "BCOV-POLICY": BRIGHTCOVE_POLICY},
            )
            with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
                text = response.read().decode("utf-8", "replace")
            self.log("HLS fetch %s (%d chars) in %.2fs" % (url, len(text), time.monotonic() - started))
            return text
        except Exception as exc:
            self.log(
                "unable to fetch text URL %s after %.2fs: %s" % (url, time.monotonic() - started, exc),
                xbmc.LOGWARNING,
            )
            return ""

    @staticmethod
    def _hls_attributes(attrs):
        result = {}
        # HLS attributes are KEY=VALUE, with quoted values that may contain commas.
        for match in re.finditer(r'([A-Z0-9-]+)=("(?:[^"\\]|\\.)*"|[^,]*)', attrs or "", re.IGNORECASE):
            key = match.group(1).upper()
            value = match.group(2).strip()
            if value.startswith('"') and value.endswith('"') and len(value) >= 2:
                value = value[1:-1]
            result[key] = value
        return result

    def _hls_media(self, playlist, media_type):
        """Return EXT-X-MEDIA renditions grouped by GROUP-ID for a media type."""
        groups = {}
        for line in (playlist or "").splitlines():
            line = line.strip()
            if not line.startswith("#EXT-X-MEDIA"):
                continue
            attrs = self._hls_attributes(line.split(":", 1)[1] if ":" in line else "")
            if attrs.get("TYPE", "").upper() != media_type.upper():
                continue
            group = attrs.get("GROUP-ID")
            if group:
                groups.setdefault(group, []).append(attrs)
        return groups

    def _write_direct_play_playlist(self, master_url, playlist, variant_uri):
        """Build a minimal local master pairing one video rendition with its audio.

        Kodi's built-in HLS demuxer stalls on Brightcove's full master playlist,
        and a video rendition alone has no audio (audio is a separate rendition).
        """
        variants = self._hls_variants(master_url, playlist)
        chosen = next((v for v in variants if v["uri"] == variant_uri), None)
        if not chosen or not chosen.get("audio"):
            return variant_uri
        renditions = self._hls_media(playlist, "AUDIO").get(chosen["audio"], [])
        if not renditions:
            return variant_uri
        audio = next((r for r in renditions if r.get("DEFAULT", "").upper() == "YES"), renditions[0])
        audio_uri = audio.get("URI")
        if not audio_uri:
            return variant_uri
        audio_uri = urllib.parse.urljoin(master_url, audio_uri)
        lines = [
            "#EXTM3U",
            "#EXT-X-VERSION:4",
            '#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="audio",NAME="%s",DEFAULT=YES,AUTOSELECT=YES%s,URI="%s"'
            % (
                audio.get("NAME") or "audio",
                ',LANGUAGE="%s"' % audio["LANGUAGE"] if audio.get("LANGUAGE") else "",
                audio_uri,
            ),
            '#EXT-X-STREAM-INF:PROGRAM-ID=0,BANDWIDTH=%d,AUDIO="audio"'
            % (chosen.get("bandwidth") or 0),
            variant_uri,
            "",
        ]
        try:
            temp_dir = xbmcvfs.translatePath("special://temp/")
            path = os.path.join(temp_dir, "taiwanplus_stream.m3u8")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write("\n".join(lines))
        except Exception as exc:
            self.log("unable to write direct play playlist: %s" % exc, xbmc.LOGWARNING)
            return variant_uri
        self.log("Direct play playlist: %s (video + audio rendition)" % path)
        return path

    def _hls_subtitles(self, master_url, playlist):
        subtitles = []
        for line in (playlist or "").splitlines():
            line = line.strip()
            if not line.startswith("#EXT-X-MEDIA"):
                continue
            attrs = self._hls_attributes(line.split(":", 1)[1] if ":" in line else "")
            if attrs.get("TYPE", "").upper() != "SUBTITLES":
                continue
            uri = attrs.get("URI")
            uri = urllib.parse.urljoin(master_url, uri) if uri else None
            # HLS subtitle renditions are playlists of subtitle segments, not a
            # subtitle file Kodi can load. Passing them to ListItem.setSubtitles()
            # blocks playback, so skip them; Brightcove's direct text tracks are
            # used instead.
            if uri and urllib.parse.urlparse(uri).path.lower().endswith((".m3u8", ".mpd")):
                continue
            subtitles.append(
                {
                    "name": attrs.get("NAME") or attrs.get("GROUP-ID") or "Subtitle",
                    "language": attrs.get("LANGUAGE") or attrs.get("LANG") or None,
                    "uri": uri,
                    "kind": "forced" if attrs.get("FORCED", "").upper() == "YES" else "subtitles",
                    "default": attrs.get("DEFAULT", "").upper() == "YES",
                    "autoselect": attrs.get("AUTOSELECT", "").upper() == "YES",
                    "forced": attrs.get("FORCED", "").upper() == "YES",
                    "source": "hls",
                    "format": "webvtt",
                    "external": True,
                }
            )
        return subtitles

    @staticmethod
    def _brightcove_text_tracks(entry):
        tracks = entry.get("text_tracks") if isinstance(entry, dict) else None
        if not isinstance(tracks, list):
            tracks = entry.get("textTracks") if isinstance(entry, dict) else None
        if not isinstance(tracks, list):
            return []
        subtitles = []
        for track in tracks:
            if not isinstance(track, dict):
                continue
            uri = track.get("src") or track.get("url") or track.get("uri")
            mime_type = str(track.get("mime_type") or track.get("mimeType") or track.get("type") or "").lower()
            fmt = "webvtt" if "vtt" in mime_type else "ttml" if "ttml" in mime_type else "srt" if "srt" in mime_type or "subrip" in mime_type else "webvtt"
            kind = str(track.get("kind") or track.get("type") or "subtitles").lower()
            # Brightcove exposes trick-play thumbnails as WebVTT metadata tracks.
            # They are not subtitles and must not be passed to Kodi's subtitle list.
            if kind in {"metadata", "thumbnail", "thumbnails", "thumb", "trickplay", "tricks", "chapters"} or "thumbnail" in kind:
                continue
            subtitles.append(
                {
                    "name": track.get("label") or track.get("name") or track.get("language") or track.get("srclang") or "Subtitle",
                    "language": track.get("srclang") or track.get("language") or track.get("lang") or None,
                    "uri": uri,
                    "kind": "forced" if "forced" in kind else kind,
                    "default": bool(track.get("default")),
                    "autoselect": bool(track.get("default")),
                    "forced": "forced" in kind or bool(track.get("forced")),
                    "source": "brightcove",
                    "format": fmt,
                    "mime_type": track.get("mime_type") or track.get("mimeType"),
                    "external": True,
                }
            )
        return subtitles

    @staticmethod
    def _merge_subtitles(subtitles):
        merged = []
        seen = set()
        for sub in subtitles or []:
            if not isinstance(sub, dict):
                continue
            uri = sub.get("uri")
            key = (uri or "", sub.get("name") or "", sub.get("language") or "", sub.get("source") or "")
            if key in seen:
                continue
            seen.add(key)
            merged.append(sub)
        return merged

    def _preferred_resolution(self):
        try:
            value = (ADDON.getSetting(PREFERRED_RESOLUTION_SETTING) or "").strip().lower()
        except Exception:
            value = ""
        if value not in PREFERRED_RESOLUTIONS:
            return PREFERRED_RESOLUTION_DEFAULT
        return value

    @staticmethod
    def _inputstream_available(name="inputstream.adaptive"):
        try:
            return bool(xbmc.getCondVisibility("System.HasAddon(%s)" % name))
        except Exception:
            return False

    def _cache_subtitle(self, uri, index, language=None, used_names=None):
        """Download a remote subtitle to a local file Kodi can load reliably."""
        if not uri:
            return None
        if not uri.startswith(("http://", "https://")):
            return uri
        started = time.monotonic()
        try:
            request = urllib.request.Request(uri, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
                data = response.read()
        except Exception as exc:
            self.log(
                "unable to download subtitle %s after %.2fs: %s" % (uri, time.monotonic() - started, exc),
                xbmc.LOGWARNING,
            )
            return None
        ext = os.path.splitext(urllib.parse.urlparse(uri).path)[1].lower()
        if ext not in (".vtt", ".srt", ".ttml", ".ass", ".ssa", ".sub"):
            ext = ".vtt"
        try:
            temp_dir = xbmcvfs.translatePath("special://temp/")
            # Name the file after the subtitle language so Kodi's subtitle menu
            # shows something meaningful instead of a generic index.
            label = re.sub(r"[^A-Za-z0-9]+", "_", str(language or "subtitle")).strip("_").lower() or "subtitle"
            name = "taiwanplus_%s" % label
            if used_names is not None:
                candidate = name
                suffix = 2
                while candidate in used_names:
                    candidate = "%s_%d" % (name, suffix)
                    suffix += 1
                name = candidate
                used_names.add(name)
            else:
                name = "%s_%d" % (name, index)
            path = os.path.join(temp_dir, name + ext)
            with open(path, "wb") as handle:
                handle.write(data)
        except Exception as exc:
            self.log("unable to cache subtitle %s: %s" % (uri, exc), xbmc.LOGWARNING)
            return None
        self.log(
            "Subtitle %d (%s) cached (%d bytes) in %.2fs: %s"
            % (index, language or "unknown", len(data), time.monotonic() - started, path)
        )
        return path

    def _choose_resolution_variant(self, master_url, preferred, master_text=None, direct_play=False):
        if not master_url or not urllib.parse.urlparse(master_url).path.lower().endswith(".m3u8"):
            return master_url
        if master_text is None:
            master_text = self._fetch_text(master_url)
        playlist = master_text
        if not playlist:
            return master_url
        # Preserve master-level audio/subtitle groups for Kodi, but only when
        # inputstream.adaptive is used. Kodi's built-in HLS demuxer can stall on
        # a master playlist with EXT-X-MEDIA groups, so direct playback selects
        # a rendition playlist (which carries muxed audio+video) instead.
        if not direct_play and re.search(r"#EXT-X-MEDIA:TYPE=(?:AUDIO|SUBTITLES)", playlist, re.IGNORECASE):
            return master_url
        variants = self._hls_variants(master_url, playlist)
        if not variants:
            return master_url
        if preferred == "auto":
            if not direct_play:
                return master_url
            chosen = max(variants, key=lambda v: ((v["height"] if v["height"] is not None else -1), v["bandwidth"]))
            return chosen["uri"]
        if preferred == "max":
            chosen = max(variants, key=lambda v: ((v["height"] if v["height"] is not None else -1), v["bandwidth"]))
            return chosen["uri"]
        target_height = None
        match = re.fullmatch(r"(\d+)p", preferred)
        if match:
            target_height = int(match.group(1))
        if target_height is None:
            return master_url
        candidates = [v for v in variants if v["height"] is not None and v["height"] <= target_height]
        if candidates:
            chosen = max(candidates, key=lambda v: ((v["height"] if v["height"] is not None else -1), v["bandwidth"]))
        else:
            # No rendition at or below the requested resolution; choose the lowest available.
            chosen = min(variants, key=lambda v: ((v["height"] if v["height"] is not None else 10**9), v["bandwidth"]))
        return chosen["uri"]

    @staticmethod
    def _hls_variants(master_url, playlist):
        variants = []
        lines = (playlist or "").splitlines()
        for index, line in enumerate(lines):
            line = line.strip()
            if not line.startswith("#EXT-X-STREAM-INF"):
                continue
            attrs = line.split(":", 1)[1] if ":" in line else ""
            uri = None
            for next_index in range(index + 1, len(lines)):
                candidate = lines[next_index].strip()
                if not candidate:
                    continue
                if candidate.startswith("#"):
                    break
                uri = candidate
                break
            if not uri:
                continue
            width = None
            height = None
            resolution = re.search(r"RESOLUTION\s*=\s*(\d+)x(\d+)", attrs, re.IGNORECASE)
            if resolution:
                width = int(resolution.group(1))
                height = int(resolution.group(2))
            bandwidth_match = re.search(r"(?:^|,)BANDWIDTH\s*=\s*(\d+)", attrs, re.IGNORECASE)
            bandwidth = int(bandwidth_match.group(1)) if bandwidth_match else 0
            audio_group = re.search(r'(?:^|,)AUDIO\s*=\s*"([^"]+)"', attrs, re.IGNORECASE)
            variants.append(
                {
                    "uri": urllib.parse.urljoin(master_url, uri),
                    "width": width,
                    "height": height,
                    "bandwidth": bandwidth,
                    "audio": audio_group.group(1) if audio_group else None,
                }
            )
        return variants

    def _play_stream(self, url, label="TaiwanPlus", subtitles=None):
        return [
            {
                "url": url,
                "format": "hls",
                "mime_type": "application/x-mpegURL",
                "default": True,
                "label": label,
                "inputstream": "inputstream.adaptive",
                "manifest_type": "hls",
                "subtitles": subtitles or [],
                "subtitle_uris": [s.get("uri") for s in (subtitles or []) if isinstance(s, dict) and s.get("uri")],
            }
        ]

    # ------------------------------------------------------------------ #
    # List item helpers                                                    #
    # ------------------------------------------------------------------ #

    def _list_item(self, name, path, is_playable, thumb=None, info=None):
        item = xbmcgui.ListItem(name, path=path)
        try:
            item.setThumbnail(thumb or "")
        except Exception:
            try:
                item.setProperty("thumbnail", thumb or "")
            except Exception:
                pass
        if info is None:
            info = {"title": name, "mediatype": "video", "mimetype": "video"}
        try:
            item.setInfo("video", info)
        except Exception:
            pass
        try:
            item.setProperty("IsPlayable", "1" if is_playable else "0")
        except Exception:
            pass
        try:
            item.setProperty("_kodi_isPlayable", "1" if is_playable else "0")
        except Exception:
            pass
        return item

    @staticmethod
    def _vod_info(vod):
        if not isinstance(vod, dict):
            return {}
        info = {"title": vod.get("title") or "", "mediatype": "video", "mimetype": "video"}
        if vod.get("description") or vod.get("shortDescription"):
            info["description"] = vod.get("description") or vod.get("shortDescription")
        if vod.get("length"):
            info["duration"] = vod.get("length")
        return info

    def _vod_list_items(self, vods, playable=True):
        items = []
        if not isinstance(vods, list):
            return items
        for vod in vods:
            if not isinstance(vod, dict):
                continue
            vod_id = vod.get("vodId")
            if vod_id is None:
                vod_id = vod.get("id")
            if vod_id is None:
                vod_id = vod.get("videoId")
            items.append(
                self._list_item(
                    vod.get("title") or "Unknown",
                    RESOLVE_PREFIX + "play/%s" % vod_id if playable else RESOLVE_PREFIX + "browse/unknown",
                    playable,
                    vod.get("image"),
                    self._vod_info(vod),
                )
            )
        return items

    def _program_list_items(self, programs):
        items = []
        if not isinstance(programs, list):
            return items
        for program in programs:
            if not isinstance(program, dict):
                continue
            program_id = program.get("programId") or program.get("id")
            if program_id is None:
                continue
            title = program.get("programTitle") or program.get("title") or program.get("name") or "Program %s" % program_id
            items.append(
                self._list_item(
                    title,
                    RESOLVE_PREFIX + "browse/program/%s" % program_id,
                    False,
                    program.get("image"),
                    {"title": title, "mediatype": "video"},
                )
            )
        return items

    def _category_items(self, category_id, data):
        items = []
        payload = data.get("data") if isinstance(data, dict) else data
        if isinstance(payload, list):
            return self._vod_list_items(payload)
        if not isinstance(payload, dict):
            return items

        subcategories = payload.get("subCategories")
        if isinstance(subcategories, list):
            for sub in subcategories:
                if not isinstance(sub, dict):
                    continue
                sub_id = sub.get("id")
                if sub_id is None:
                    continue
                items.append(
                    self._list_item(
                        sub.get("name") or sub.get("title") or "Category %s" % sub_id,
                        RESOLVE_PREFIX + "browse/category/%s" % sub_id,
                        False,
                        sub.get("image"),
                        {"title": sub.get("name") or sub.get("title") or "Category"},
                    )
                )

        items.extend(self._program_list_items(payload.get("programs")))

        vods = payload.get("vods")
        if not isinstance(vods, list):
            vods = payload.get("data") if isinstance(payload.get("data"), list) else []
        items.extend(self._vod_list_items(vods))
        return items

    def _subcategories_for(self, category_id):
        try:
            data = self._request_json("category/%d" % CATEGORY_TYPE_PROGRAM, method="GET")
        except Exception as exc:
            self.log("unable to load subcategories for %s: %s" % (category_id, exc), xbmc.LOGWARNING)
            return []
        categories = data.get("data") if isinstance(data, dict) else None
        categories = categories if isinstance(categories, list) else []

        def find(categories):
            for category in categories:
                if not isinstance(category, dict):
                    continue
                if str(category.get("id")) == str(category_id):
                    return category
                found = find(category.get("subCategories") or [])
                if found is not None:
                    return found
            return None

        category = find(categories)
        subcategories = category.get("subCategories") if isinstance(category, dict) else None
        if not isinstance(subcategories, list):
            return []
        items = []
        for sub in subcategories:
            if not isinstance(sub, dict):
                continue
            sub_id = sub.get("id")
            if sub_id is None:
                continue
            items.append(
                self._list_item(
                    sub.get("name") or sub.get("title") or "Category %s" % sub_id,
                    RESOLVE_PREFIX + "browse/category/%s" % sub_id,
                    False,
                    sub.get("image"),
                    {"title": sub.get("name") or sub.get("title") or "Category"},
                )
            )
        return items

    # ------------------------------------------------------------------ #
    # Browse                                                               #
    # ------------------------------------------------------------------ #

    def _root(self):
        items = []
        items.append(self._list_item("Live", RESOLVE_PREFIX + "play/" + LIVE_PATH, True, "", {"title": "Live"}))

        for category_type in (CATEGORY_TYPE_PROGRAM, CATEGORY_TYPE_NEWS):
            try:
                data = self._request_json("category/%d" % category_type, method="GET")
            except Exception as exc:
                self.log("category %d unavailable: %s" % (category_type, exc), xbmc.LOGWARNING)
                continue
            categories = data.get("data") if isinstance(data, dict) else None
            categories = categories if isinstance(categories, list) else []
            for category in categories:
                if not isinstance(category, dict):
                    continue
                category_id = category.get("id")
                if category_id is None:
                    continue
                items.append(
                    self._list_item(
                        category.get("name") or category.get("title") or "Category %s" % category_id,
                        RESOLVE_PREFIX + "browse/category/%s" % category_id,
                        False,
                        category.get("image"),
                        {"title": category.get("name") or category.get("title") or "Category"},
                    )
                )

        items.append(
            self._list_item(
                "Search",
                RESOLVE_PREFIX + "search",
                False,
                "",
                {"title": "Search"},
            )
        )
        return items

    def _browse(self, sub):
        if sub == "":
            return self._root()
        if sub.startswith("category/"):
            category_id = sub[len("category/"):]
            data = self._request_json(
                "category/%s/contents/page/1/size/%d" % (category_id, PAGE_SIZE),
                method="GET",
            )
            items = self._category_items(category_id, data)
            if not items:
                items = self._subcategories_for(category_id)
            return items
        if sub.startswith("program/"):
            rest = sub[len("program/"):]
            if "/season/" in rest:
                program_id, season_id = rest.split("/season/", 1)
                data = self._request_json(
                    "program/%s/season/%s/vods/page/1/size/%d" % (program_id, season_id, PAGE_SIZE),
                    method="GET",
                )
            else:
                program_id = rest
                data = self._request_json(
                    "program/%s/vods/page/1/size/%d" % (program_id, PAGE_SIZE),
                    method="GET",
                )
            vods = data.get("data") if isinstance(data, dict) else None
            vods = vods.get("vods") if isinstance(vods, dict) else vods
            return self._vod_list_items(vods if isinstance(vods, list) else [])
        return self._root()

    def _popular_searches(self):
        data = self._request_json("search/popular", method="GET")
        results = data.get("data") if isinstance(data, dict) else None
        results = results.get("searchResultData") if isinstance(results, dict) else results
        items = []
        if isinstance(results, list):
            for vod in results:
                if not isinstance(vod, dict):
                    continue
                items.append(
                    self._list_item(
                        vod.get("title") or "Result",
                        RESOLVE_PREFIX + "search/" + urllib.parse.quote(str(vod.get("keyword") or ""), safe=""),
                        False,
                        vod.get("image"),
                        self._vod_info(vod),
                    )
                )
        return items

    def _search_keyword_prompt(self):
        try:
            keyboard = xbmc.Keyboard("", "Search TaiwanPlus")
            keyboard.setHiddenInput(False)
            keyboard.doModal()
            if not keyboard.isConfirmed():
                return self._popular_searches()
            keyword = keyboard.getText().strip()
        except Exception as exc:
            self.log("search keyboard unavailable: %s" % exc, xbmc.LOGWARNING)
            keyword = ""
        if not keyword:
            return self._popular_searches()
        return self._search(keyword)

    def _search(self, keyword):
        if not keyword:
            return self._popular_searches()
        data = self._request_json(
            "search",
            method="POST",
            payload={
                "categoryType": CATEGORY_TYPE_PROGRAM,
                "keyword": keyword,
                "tagId": None,
                "page": 1,
                "size": PAGE_SIZE,
            },
        )
        results = data.get("data") if isinstance(data, dict) else None
        results = results.get("searchResultData") if isinstance(results, dict) else results
        return self._search_results(results)

    def _search_results(self, results):
        items = []
        if not isinstance(results, list):
            return items
        for vod in results:
            if not isinstance(vod, dict):
                continue
            is_vod = vod.get("type") == TYPE_VOD
            vod_id = vod.get("vodId")
            if vod_id is None:
                vod_id = vod.get("id")
            if vod_id is None:
                vod_id = vod.get("videoId")
            items.append(
                self._list_item(
                    vod.get("title") or "Result",
                    RESOLVE_PREFIX + "play/%s" % vod_id if is_vod else RESOLVE_PREFIX + "search/" + urllib.parse.quote(str(vod.get("title") or ""), safe=""),
                    is_vod,
                    vod.get("image"),
                    self._vod_info(vod),
                )
            )
        return items

    # ------------------------------------------------------------------ #
    # Play                                                                #
    # ------------------------------------------------------------------ #

    def _play_vod(self, vod_id):
        started = time.monotonic()
        self.log("Play VOD %s: requesting detail" % vod_id)
        data = self._request_json("vods/%s/detail" % vod_id, method="GET")
        detail = data.get("data") if isinstance(data, dict) else None
        video_id = None
        if isinstance(detail, dict):
            video_id = detail.get("brightcoveVideoId")
        if not video_id and isinstance(data, dict) and isinstance(data.get("data"), dict):
            video_id = data["data"].get("brightcoveVideoId")
        if not video_id:
            self.log("Unable to resolve brightcove video id for vod %s" % vod_id, xbmc.LOGWARNING)
            return []
        self.log("Play VOD %s: brightcove video id %s (%.2fs)" % (vod_id, video_id, time.monotonic() - started))
        result = self._brightcove_stream_url_and_subtitles(video_id)
        if not result or not result[0]:
            self.log("Unable to resolve brightcove stream for %s" % video_id, xbmc.LOGWARNING)
            return []
        self.log("Play VOD %s: stream ready in %.2fs: %s" % (vod_id, time.monotonic() - started, result[0]))
        return self._play_stream(result[0], "TaiwanPlus", result[1])

    def _play_live(self):
        started = time.monotonic()
        self.log("Play live: requesting brightcove video id")
        data = self._request_json("live/bcvideoid", method="GET")
        video_id = None
        if isinstance(data, dict):
            video_id = data.get("data")
        if not video_id and isinstance(data, dict) and isinstance(data.get("data"), dict):
            video_id = data["data"].get("brightcoveVideoId")
        if not video_id:
            self.log("Unable to resolve live brightcove video id", xbmc.LOGWARNING)
            return []
        self.log("Play live: brightcove video id %s (%.2fs)" % (video_id, time.monotonic() - started))
        result = self._brightcove_stream_url_and_subtitles(video_id)
        if not result or not result[0]:
            self.log("Unable to resolve live brightcove stream for %s" % video_id, xbmc.LOGWARNING)
            return []
        self.log("Play live: stream ready in %.2fs: %s" % (time.monotonic() - started, result[0]))
        return self._play_stream(result[0], "TaiwanPlus Live", result[1])


def aescrypt_encrypt(message):
    """AES/GCM-NoPadding encrypt -> Base64 (Android Base64.DEFAULT).

    Reverse-engineered from com.tw.taiwanplus.remote.network.AESCrypt:
      key   = b"hbHng5BdV9urtepKZPMynFrBVt98NkCk"
      iv    = b"4bue3paq7Ukg"
      tag   = 128 bits, appended to ciphertext, then Base64 (adds trailing \n)
    """
    if AES is None:
        raise RuntimeError("AES (pycryptodome/Cryptodome) is required for auth hash generation")
    data = message.encode("utf-8")
    cipher = AES.new(AES_KEY, AES.MODE_GCM, nonce=AES_IV, mac_len=AES_TAG_BITS // 8)
    encrypted = cipher.encrypt(data) + cipher.digest()   # append GCM tag (Java/Android order)
    return base64.b64encode(encrypted).decode("ascii") + "\n"   # Android Base64.DEFAULT


# ---------------------------------------------------------------------- #
# Classic Kodi plugin entry point                                         #
# ---------------------------------------------------------------------- #

def main(args=None):
    """Kodi invokes `main.py` with sys.argv = [url, handle, querystring]."""
    import sys

    if args is None:
        args = sys.argv
    url = args[0] if len(args) > 0 else ""
    try:
        handle = int(args[1]) if len(args) > 1 else -1
    except (TypeError, ValueError):
        handle = -1

    plugin = TaiwanPlus()
    started = time.monotonic()

    try:
        result = plugin._dispatch(url)
    except Exception as exc:  # never crash Kodi; surface a failure instead
        plugin.log("dispatch error: %s" % exc, xbmc.LOGERROR)
        xbmcplugin.endOfDirectory(handle, succeeded=False)
        return

    if result is None:
        xbmcplugin.endOfDirectory(handle, succeeded=False)
        return

    # Playback resolution: a list of stream dicts (or a plain stream URL).
    if _is_stream_result(result):
        streams = result if isinstance(result, list) else [result]
        first = streams[0]
        if isinstance(first, dict):
            stream_url = first.get("url") or ""
            label = first.get("label") or "TaiwanPlus"
        else:
            stream_url = first
            label = "TaiwanPlus"
            first = {}
        li = xbmcgui.ListItem(label, path=stream_url)
        try:
            li.setProperty("IsPlayable", "true")
        except Exception:
            pass
        try:
            mime_type = first.get("mime_type") or "application/x-mpegURL"
            li.setMimeType(mime_type)
        except Exception:
            pass
        try:
            li.setContentLookup(False)
        except Exception:
            pass
        inputstream = first.get("inputstream") or "inputstream.adaptive"
        inputstream_available = plugin._inputstream_available(inputstream)
        if inputstream_available:
            try:
                li.setProperty("inputstream", inputstream)
                li.setProperty("inputstream.adaptive.manifest_type", first.get("manifest_type") or "hls")
            except Exception:
                pass
        else:
            plugin.log("inputstream addon %s not available, using direct playback" % inputstream)
        subtitle_entries = []
        if isinstance(first.get("subtitles"), list):
            subtitle_entries = [
                (sub.get("uri"), sub.get("language") or sub.get("name"))
                for sub in first["subtitles"]
                if isinstance(sub, dict) and sub.get("uri")
            ]
        if not subtitle_entries:
            subtitle_entries = [(uri, None) for uri in (first.get("subtitle_uris") or [])]
        local_subtitles = []
        used_subtitle_names = set()
        for index, (uri, language) in enumerate(subtitle_entries):
            # Only pass real subtitle files to Kodi; HLS/DASH playlists block playback.
            if not uri or urllib.parse.urlparse(uri).path.lower().endswith((".m3u8", ".mpd")):
                continue
            path = plugin._cache_subtitle(uri, index, language, used_subtitle_names)
            if path:
                local_subtitles.append(path)
        if local_subtitles:
            try:
                li.setSubtitles(local_subtitles)
            except Exception:
                pass
        plugin.log(
            "Playing %s: url=%s, %d subtitle(s), inputstream=%s (resolved in %.2fs)"
            % (
                label,
                stream_url,
                len(local_subtitles),
                inputstream if inputstream_available else "direct",
                time.monotonic() - started,
            )
        )
        xbmcplugin.setResolvedUrl(handle, bool(stream_url), li)
        return

    # Directory listing.
    for item in result:
        path = item.getPath()
        is_folder = not _is_playable(item)
        xbmcplugin.addDirectoryItem(handle, path, item, is_folder)
    try:
        xbmcplugin.setContent(handle, "videos")
    except Exception:
        pass
    xbmcplugin.endOfDirectory(handle, succeeded=True)


def _is_stream_result(result):
    if not result:
        return False
    first = result[0] if isinstance(result, list) else result
    if isinstance(first, xbmcgui.ListItem):
        return False
    return isinstance(first, dict) and "url" in first or isinstance(first, str)


def _is_playable(item):
    try:
        return item.getProperty("_kodi_isPlayable") == "1"
    except Exception:
        return False


if __name__ == "__main__":
    main()
