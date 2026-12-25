"""PhoneBox Hybrid Karaoke Lyrics & Spotify Bridge Service.

Runs silently in the background on Windows:
- Watches local PhoneBoxAgent (/api/state) for the active PC media track.
- Fetches word-synced karaoke lyrics (or line-synced / plain fallback) from LRCLIB
  with smart search scoring and local disk caching.
- Optionally enriches Spotify tracks with Spotify Web API (640/300px HD album art,
  exact Track ID, album info, and remote-device playback tracking when PC is idle).
- Pushes compact payloads to PhoneBoxAgent's built-in /api/push/pb_lyrics and
  /api/push/pb_lyrics_art endpoints (works over PhoneBox's existing USB tunnel).
"""
from __future__ import annotations

import base64
import ctypes
from ctypes import wintypes
import hashlib
import json
import logging
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

PHONEBOX_API = "http://127.0.0.1:8765"
LRCLIB_API = "https://lrclib.net/api"
SPOTIFY_API = "https://api.spotify.com/v1"
SPOTIFY_TOKEN_URL = "https://accounts.spotify.com/api/token"

ROAMING_DIR = Path(os.environ.get("APPDATA", "")) / "PhoneBox"
LOCAL_DIR = Path(os.environ.get("LOCALAPPDATA", "")) / "PhoneBox"
CACHE_DIR = ROAMING_DIR / "lyrics_cache"
MEDIA_ART_CACHE_DIR = ROAMING_DIR / "media_art_cache"
SPOTIFY_AUTH_PATH = ROAMING_DIR / "spotify_auth.json"
LOG_PATH = LOCAL_DIR / "lyrics_bridge.log"
LOCK_PATH = LOCAL_DIR / "lyrics_bridge.pid"

USER_AGENT = "PhoneBoxKaraokeBridge/1.0 (https://github.com/ersinkoc/phonebox)"
BROWSER_USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
MAX_PUSH_BYTES = 54_000        # PhoneBox /api/push accepts ~64KB; leave safe headroom
MAX_ART_BYTES = 42_000         # ~56KB once base64-encoded
MAX_MEDIA_ART_RAW_BYTES = 38_000  # ~50.6KB once base64-encoded (< MAX_PUSH_BYTES)

CACHE_DIR.mkdir(parents=True, exist_ok=True)
MEDIA_ART_CACHE_DIR.mkdir(parents=True, exist_ok=True)
LOCAL_DIR.mkdir(parents=True, exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.FileHandler(LOG_PATH, encoding="utf-8"),
        *( [logging.StreamHandler(sys.stdout)] if sys.stdout and not sys.stdout.closed else [] ),
    ],
)
log = logging.getLogger("lyrics_bridge")


# ---------------------------------------------------------------------------
# HTTP helpers
# ---------------------------------------------------------------------------

def http_json(
    url: str,
    method: str = "GET",
    body: Any = None,
    headers: dict[str, str] | None = None,
    timeout: float = 8.0,
) -> tuple[int, Any, dict[str, str]]:
    hdrs = {"User-Agent": USER_AGENT}
    if headers:
        hdrs.update(headers)
    data = None
    if body is not None:
        if isinstance(body, (bytes, bytearray)):
            data = bytes(body)
        elif isinstance(body, str):
            data = body.encode("utf-8")
        else:
            data = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            resp_hdrs = {k.lower(): v for k, v in resp.headers.items()}
            if not raw:
                return resp.status, None, resp_hdrs
            try:
                return resp.status, json.loads(raw.decode("utf-8")), resp_hdrs
            except json.JSONDecodeError:
                return resp.status, raw.decode("utf-8", "replace"), resp_hdrs
    except urllib.error.HTTPError as e:
        resp_hdrs = {k.lower(): v for k, v in (e.headers.items() if e.headers else [])}
        try:
            err_body = e.read().decode("utf-8", "replace")
        except Exception:
            err_body = ""
        return e.code, err_body, resp_hdrs


def http_bytes(url: str, timeout: float = 8.0, user_agent: str | None = None) -> tuple[int, bytes, str]:
    req = urllib.request.Request(url, headers={"User-Agent": user_agent or USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read(), resp.headers.get("Content-Type", "image/jpeg")
    except urllib.error.HTTPError as e:
        return e.code, b"", ""
    except Exception:
        return 0, b"", ""


# ---------------------------------------------------------------------------
# LRCLIB parsers (lyricsfile word-sync YAML + standard LRC)
# ---------------------------------------------------------------------------

def _unquote_yaml(val: str) -> str:
    s = val.strip()
    if len(s) >= 2 and s[0] == "'" and s[-1] == "'":
        return s[1:-1].replace("''", "'")
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        try:
            return json.loads(s)
        except Exception:
            return s[1:-1]
    return s


def parse_lyricsfile(yaml_text: str) -> list[list[Any]]:
    """Parse LRCLIB's YAML lyricsfile into compact [[startMs, endMs, text, [[ws, we, wt], ...]], ...]."""
    if not yaml_text or "lines:" not in yaml_text:
        return []

    raw_lines: list[dict[str, Any]] = []
    in_lines = False
    cur_line: dict[str, Any] | None = None
    in_words = False
    cur_word: dict[str, Any] | None = None

    for raw in yaml_text.splitlines():
        if not in_lines:
            if raw.strip() == "lines:":
                in_lines = True
            continue

        # New line entry: "- text: ..." or "- start_ms: ..."
        if raw.startswith("- "):
            in_words = False
            cur_word = None
            cur_line = {"text": "", "start_ms": None, "end_ms": None, "words": []}
            raw_lines.append(cur_line)
            rest = raw[2:].strip()
            if ":" in rest:
                k, v = rest.split(":", 1)
                k = k.strip()
                if k == "text":
                    cur_line["text"] = _unquote_yaml(v)
                elif k in ("start_ms", "end_ms") and v.strip():
                    try:
                        cur_line[k] = int(float(v.strip()))
                    except ValueError:
                        pass
            continue

        if cur_line is None:
            continue

        stripped = raw.strip()
        if not stripped:
            continue

        # Indented under a line
        if raw.startswith("  - ") and in_words:
            cur_word = {"text": "", "start_ms": None, "end_ms": None}
            cur_line["words"].append(cur_word)
            rest = raw[4:].strip()
            if ":" in rest:
                k, v = rest.split(":", 1)
                k = k.strip()
                if k == "text":
                    cur_word["text"] = _unquote_yaml(v)
                elif k in ("start_ms", "end_ms") and v.strip():
                    try:
                        cur_word[k] = int(float(v.strip()))
                    except ValueError:
                        pass
            continue

        if raw.startswith("    ") and in_words and cur_word is not None:
            if ":" in stripped:
                k, v = stripped.split(":", 1)
                k = k.strip()
                if k == "text":
                    cur_word["text"] = _unquote_yaml(v)
                elif k in ("start_ms", "end_ms") and v.strip():
                    try:
                        cur_word[k] = int(float(v.strip()))
                    except ValueError:
                        pass
            continue

        if raw.startswith("  ") and not raw.startswith("   "):
            if stripped == "words:":
                in_words = True
                cur_word = None
            else:
                in_words = False
                cur_word = None
                if ":" in stripped:
                    k, v = stripped.split(":", 1)
                    k = k.strip()
                    if k == "text":
                        cur_line["text"] = _unquote_yaml(v)
                    elif k in ("start_ms", "end_ms") and v.strip():
                        try:
                            cur_line[k] = int(float(v.strip()))
                        except ValueError:
                            pass

    # Normalize timestamps and infer missing end_ms cleanly
    compact: list[list[Any]] = []
    valid = [ln for ln in raw_lines if ln["start_ms"] is not None]
    valid.sort(key=lambda x: x["start_ms"])

    for idx, ln in enumerate(valid):
        start_ms = ln["start_ms"]
        next_start = valid[idx + 1]["start_ms"] if idx + 1 < len(valid) else start_ms + 5000
        end_ms = ln["end_ms"] if ln["end_ms"] is not None and ln["end_ms"] > start_ms else next_start
        text = (ln["text"] or "").strip()

        words_raw = [w for w in ln["words"] if w["start_ms"] is not None and w["text"] != ""]
        words_compact: list[list[Any]] = []
        for wi, w in enumerate(words_raw):
            ws = w["start_ms"]
            if w["end_ms"] is not None and w["end_ms"] > ws:
                we = w["end_ms"]
            elif wi + 1 < len(words_raw) and words_raw[wi + 1]["start_ms"] > ws:
                we = words_raw[wi + 1]["start_ms"]
            else:
                we = max(ws + 180, min(end_ms, ws + 1200))
            words_compact.append([ws, we, w["text"]])

        if not text and words_compact:
            text = "".join(w[2] for w in words_compact).strip()

        if words_compact:
            compact.append([start_ms, end_ms, text, words_compact])
        else:
            compact.append([start_ms, end_ms, text])

    return compact


LRC_STAMP_RE = re.compile(r"\[(\d{1,3}):(\d{1,2})(?:[.:](\d{1,3}))?\]")


def parse_lrc(lrc_text: str) -> list[list[Any]]:
    """Parse standard synced LRC into [[startMs, endMs, text], ...]."""
    entries: list[tuple[int, str]] = []
    for raw in (lrc_text or "").splitlines():
        stamps = list(LRC_STAMP_RE.finditer(raw))
        if not stamps:
            continue
        text = LRC_STAMP_RE.sub("", raw).strip()
        for m in stamps:
            mins = int(m.group(1))
            secs = int(m.group(2))
            frac = m.group(3) or "0"
            if len(frac) == 1:
                ms_frac = int(frac) * 100
            elif len(frac) == 2:
                ms_frac = int(frac) * 10
            else:
                ms_frac = int(frac[:3])
            ms = (mins * 60 + secs) * 1000 + ms_frac
            entries.append((ms, text))
    entries.sort(key=lambda x: x[0])
    out: list[list[Any]] = []
    for i, (ms, text) in enumerate(entries):
        end_ms = entries[i + 1][0] if i + 1 < len(entries) else ms + 5000
        out.append([ms, max(ms + 200, end_ms), text])
    return out


# ---------------------------------------------------------------------------
# Smart LRCLIB fetcher with word-sync preference + disk cache
# ---------------------------------------------------------------------------

CLEAN_TITLE_RE = re.compile(
    r"\s*[\(\[](?:feat\.?|ft\.?|with\s+|official\s+|remaster|deluxe|bonus|explicit|radio\s+edit|live|audio|video|lyric).*?[\)\]]",
    re.I,
)
STRIP_PUNCT_RE = re.compile(r"[^\w\s]", re.UNICODE)


def _norm(s: str) -> str:
    return " ".join(STRIP_PUNCT_RE.sub(" ", (s or "").lower()).split())


def _clean_title(title: str) -> str:
    cleaned = CLEAN_TITLE_RE.sub("", title or "").strip()
    cleaned = re.sub(r"\s+-\s+(?:remaster|live|radio edit|single version|acoustic).*$", "", cleaned, flags=re.I).strip()
    return cleaned or (title or "").strip()


def _primary_artist(artist: str) -> str:
    parts = re.split(r"\s*(?:,|&|feat\.?|ft\.?|x\s)\s*", artist or "", flags=re.I)
    return parts[0].strip() if parts else (artist or "").strip()


def _score_candidate(cand: dict[str, Any], title: str, artist: str, dur_sec: float) -> float:
    score = 0.0
    nt = _norm(_clean_title(title))
    na = _norm(_primary_artist(artist))
    ct = _norm(_clean_title(cand.get("trackName") or cand.get("name") or ""))
    ca = _norm(cand.get("artistName") or "")

    # Title match
    if ct == nt and nt:
        score += 50.0
    elif nt and (nt in ct or ct in nt):
        score += 30.0
    else:
        return -100.0

    # Artist match
    if na and (na == ca or na in ca or ca in na):
        score += 35.0
    else:
        score -= 25.0

    # Duration match
    cdur = cand.get("duration")
    if dur_sec > 0 and isinstance(cdur, (int, float)) and cdur > 0:
        diff = abs(float(cdur) - dur_sec)
        if diff <= 2.5:
            score += 35.0
        elif diff <= 5.5:
            score += 20.0
        elif diff <= 10.0:
            score += 5.0
        else:
            score -= 60.0  # Wrong version / remix / extended edit

    # Strongly prefer word-synced karaoke > line-synced > plain
    if cand.get("hasWordSync") and cand.get("lyricsfile"):
        score += 45.0
    elif cand.get("syncedLyrics"):
        score += 20.0
    elif cand.get("plainLyrics"):
        score += 5.0
    elif cand.get("instrumental"):
        score += 10.0
    else:
        score -= 50.0

    return score


def _cache_path(title: str, artist: str, dur_sec: int) -> Path:
    key = f"{_norm(artist)}|{_norm(title)}|{dur_sec // 3}"
    h = hashlib.sha1(key.encode("utf-8")).hexdigest()[:16]
    return CACHE_DIR / f"{h}.json"


def _build_lyrics_result(cand: dict[str, Any]) -> dict[str, Any]:
    if cand.get("instrumental") and not cand.get("syncedLyrics") and not cand.get("lyricsfile"):
        return {"status": "instrumental", "source": "lrclib", "wordSync": False, "lines": [], "plain": ""}

    if cand.get("hasWordSync") and cand.get("lyricsfile"):
        lines = parse_lyricsfile(cand["lyricsfile"])
        has_words = any(len(ln) >= 4 and ln[3] for ln in lines)
        if lines and has_words:
            return {"status": "ok", "source": "lrclib-word", "wordSync": True, "lines": lines, "plain": ""}

    if cand.get("syncedLyrics"):
        lines = parse_lrc(cand["syncedLyrics"])
        if lines:
            return {"status": "ok", "source": "lrclib-line", "wordSync": False, "lines": lines, "plain": ""}

    if cand.get("plainLyrics"):
        return {
            "status": "plain",
            "source": "lrclib-plain",
            "wordSync": False,
            "lines": [],
            "plain": cand["plainLyrics"][:12000],
        }

    return {"status": "notfound", "source": "lrclib", "wordSync": False, "lines": [], "plain": ""}


def _first_lyric_ms(cand: dict[str, Any]) -> int | None:
    if cand.get("hasWordSync") and cand.get("lyricsfile"):
        lines = parse_lyricsfile(cand["lyricsfile"])
        for ln in lines:
            if ln[2]:
                return int(ln[0])
    if cand.get("syncedLyrics"):
        lines = parse_lrc(cand["syncedLyrics"])
        for ln in lines:
            if ln[2]:
                return int(ln[0])
    return None


def fetch_lyrics(title: str, artist: str, album: str, dur_ms: int) -> dict[str, Any]:
    dur_sec = round(dur_ms / 1000) if dur_ms > 0 else 0
    cpath = _cache_path(title, artist, dur_sec)
    if cpath.exists():
        try:
            cached = json.loads(cpath.read_text(encoding="utf-8"))
            age = time.time() - cached.get("_cachedAt", 0)
            # Re-check notfound after 6 hours; keep found lyrics for 30 days
            ttl = 6 * 3600 if cached.get("status") == "notfound" else 30 * 86400
            if age < ttl:
                return cached
        except Exception:
            pass

    candidates: list[dict[str, Any]] = []
    seen_ids: set[Any] = set()

    def _add(cand: Any) -> None:
        if not isinstance(cand, dict):
            return
        cid = cand.get("id")
        if cid is not None and cid in seen_ids:
            return
        if cid is not None:
            seen_ids.add(cid)
        candidates.append(cand)

    primary_artist = _primary_artist(artist)
    clean_t = _clean_title(title)

    # 1. Exact album match (best reference for true track timing!)
    exact_cand: dict[str, Any] | None = None
    params_exact: dict[str, Any] = {"track_name": title, "artist_name": primary_artist}
    if album:
        params_exact["album_name"] = album
    if dur_sec > 0:
        params_exact["duration"] = dur_sec
    st, data, _ = http_json(f"{LRCLIB_API}/get?{urllib.parse.urlencode(params_exact)}", timeout=8.0)
    if st == 200 and isinstance(data, dict):
        exact_cand = data
        _add(data)

    # 2. If exact match isn't word-synced, also try /api/get without album + structured /api/search
    if not (exact_cand and exact_cand.get("hasWordSync") and exact_cand.get("lyricsfile")):
        if album:
            params_no_album: dict[str, Any] = {"track_name": title, "artist_name": primary_artist}
            if dur_sec > 0:
                params_no_album["duration"] = dur_sec
            st2, data2, _ = http_json(f"{LRCLIB_API}/get?{urllib.parse.urlencode(params_no_album)}", timeout=8.0)
            if st2 == 200:
                _add(data2)

        st3, sdata, _ = http_json(
            f"{LRCLIB_API}/search?{urllib.parse.urlencode({'track_name': clean_t, 'artist_name': primary_artist})}",
            timeout=8.0,
        )
        if st3 == 200 and isinstance(sdata, list):
            for c in sdata:
                _add(c)

        if not candidates:
            q = f"{primary_artist} {clean_t}".strip()
            st4, sdata2, _ = http_json(f"{LRCLIB_API}/search?{urllib.parse.urlencode({'q': q})}", timeout=8.0)
            if st4 == 200 and isinstance(sdata2, list):
                for c in sdata2:
                    _add(c)

    # Reference start timestamp from exact album match (guards against picking a differently timed video/edit!)
    ref_first_ms = _first_lyric_ms(exact_cand) if exact_cand else None

    best_cand: dict[str, Any] | None = None
    best_score = -999.0
    for cand in candidates:
        sc = _score_candidate(cand, title, artist, float(dur_sec))
        if ref_first_ms is not None and cand is not exact_cand:
            c_first = _first_lyric_ms(cand)
            if c_first is not None and abs(c_first - ref_first_ms) > 2500:
                sc -= 80.0  # Reject mismatched intro/edit timing
        if sc > best_score and sc >= 35.0:
            best_score = sc
            best_cand = cand

    result = _build_lyrics_result(best_cand) if best_cand else {
        "status": "notfound",
        "source": "lrclib",
        "wordSync": False,
        "lines": [],
        "plain": "",
    }
    result["_cachedAt"] = time.time()
    try:
        cpath.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass
    return result


# ---------------------------------------------------------------------------
# Spotify Web API Client (optional enrichment + multi-device tracking)
# ---------------------------------------------------------------------------

class SpotifyClient:
    def __init__(self) -> None:
        self.auth: dict[str, Any] | None = None
        self.auth_mtime: float = 0.0
        self.backoff_until: float = 0.0
        self.art_cache: dict[str, str] = {}
        self.reload_auth()

    def reload_auth(self) -> bool:
        if not SPOTIFY_AUTH_PATH.exists():
            self.auth = None
            return False
        try:
            mtime = SPOTIFY_AUTH_PATH.stat().st_mtime
            if self.auth is not None and mtime == self.auth_mtime:
                return True
            data = json.loads(SPOTIFY_AUTH_PATH.read_text(encoding="utf-8"))
            if data.get("client_id") and data.get("refresh_token"):
                self.auth = data
                self.auth_mtime = mtime
                log.info("Loaded Spotify Web API credentials (%s)", data.get("user_display_name", "authorized"))
                return True
        except Exception as e:
            log.warning("Could not load Spotify auth: %s", e)
        self.auth = None
        return False

    @property
    def enabled(self) -> bool:
        self.reload_auth()
        return self.auth is not None

    def _ensure_token(self) -> str | None:
        if not self.enabled or self.auth is None:
            return None
        now = time.time()
        if self.auth.get("access_token") and now < float(self.auth.get("expires_at", 0)) - 60:
            return self.auth["access_token"]

        form: dict[str, str] = {
            "grant_type": "refresh_token",
            "refresh_token": self.auth["refresh_token"],
            "client_id": self.auth["client_id"],
        }
        if self.auth.get("client_secret"):
            form["client_secret"] = self.auth["client_secret"]

        encoded = urllib.parse.urlencode(form).encode("utf-8")
        status, data, _ = http_json(
            SPOTIFY_TOKEN_URL,
            method="POST",
            body=encoded,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            timeout=10.0,
        )
        if status == 200 and isinstance(data, dict) and data.get("access_token"):
            self.auth["access_token"] = data["access_token"]
            self.auth["expires_at"] = now + int(data.get("expires_in", 3600))
            if data.get("refresh_token"):
                self.auth["refresh_token"] = data["refresh_token"]
            try:
                SPOTIFY_AUTH_PATH.write_text(json.dumps(self.auth, indent=2), encoding="utf-8")
                self.auth_mtime = SPOTIFY_AUTH_PATH.stat().st_mtime
            except Exception:
                pass
            return self.auth["access_token"]

        log.warning("Spotify token refresh failed (HTTP %s): %s", status, str(data)[:200])
        self.backoff_until = now + 60
        return None

    def get_player(self) -> dict[str, Any] | None:
        now = time.time()
        if now < self.backoff_until:
            return None
        token = self._ensure_token()
        if not token:
            return None
        status, data, hdrs = http_json(
            f"{SPOTIFY_API}/me/player",
            headers={"Authorization": f"Bearer {token}"},
            timeout=8.0,
        )
        if status == 200 and isinstance(data, dict):
            return data
        if status == 204:
            return {}
        if status == 429:
            retry_after = int(hdrs.get("retry-after", "15") or "15")
            log.warning("Spotify rate limit (429), backing off %ss", retry_after)
            self.backoff_until = now + max(10, retry_after)
        elif status == 401:
            if self.auth:
                self.auth["expires_at"] = 0
        return None

    def fetch_art_data_uri(self, images: list[dict[str, Any]]) -> str:
        if not images:
            return ""
        # Prefer ~300px image (retina-sharp for phone overlay and fits comfortably in /api/push)
        # Or 640px if it happens to be compact enough (< MAX_ART_BYTES)
        sorted_imgs = sorted(images, key=lambda x: int(x.get("width") or 0), reverse=True)
        # Order: try 300px first, then 640px if small, then fallback smallest
        candidates = []
        for img in sorted_imgs:
            w = int(img.get("width") or 0)
            if 200 <= w <= 400:
                candidates.append(img["url"])
        for img in sorted_imgs:
            if img.get("url") and img["url"] not in candidates:
                candidates.append(img["url"])

        for url in candidates:
            if url in self.art_cache:
                return self.art_cache[url]
            status, raw, ctype = http_bytes(url, timeout=8.0)
            if status == 200 and 0 < len(raw) <= MAX_ART_BYTES:
                uri = f"data:{ctype};base64,{base64.b64encode(raw).decode('ascii')}"
                if len(self.art_cache) > 40:
                    self.art_cache.clear()
                self.art_cache[url] = uri
                return uri
        return ""


# ---------------------------------------------------------------------------
# PhoneBox Push helper
# ---------------------------------------------------------------------------

def push_to_phonebox(key: str, payload: dict[str, Any]) -> bool:
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    # If word-synced payload is unusually huge (> MAX_PUSH_BYTES), gracefully strip word timings
    if len(raw) > MAX_PUSH_BYTES and payload.get("lines"):
        stripped = dict(payload)
        stripped["wordSync"] = False
        stripped["lines"] = [[ln[0], ln[1], ln[2]] for ln in payload["lines"]]
        raw = json.dumps(stripped, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(raw) > MAX_PUSH_BYTES:
        log.warning("Payload for %s still too large (%d bytes), skipping", key, len(raw))
        return False

    status, _, _ = http_json(
        f"{PHONEBOX_API}/api/push/{key}",
        method="POST",
        body=raw,
        headers={"Content-Type": "application/json"},
        timeout=5.0,
    )
    return status == 200


def track_key_of(app: str, title: str, artist: str, dur_ms: int) -> str:
    return f"{app}\n{title}\n{artist}\n{dur_ms}"


# ---------------------------------------------------------------------------
# Fallback Media Artwork Resolver (Disney+, Netflix, Prime, Max, local video, music)
# ---------------------------------------------------------------------------

_STREAMING_SERVICE_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\s*[|—–\-·:]\s*(?:watch\s+on\s+|ver\s+en\s+)?disney\s*(?:\+|plus)\s*$", re.I), "Disney+"),
    (re.compile(r"^\s*disney\s*(?:\+|plus)\s*[|—–\-·:]\s*", re.I), "Disney+"),
    (re.compile(r"\s*[|—–\-·:]\s*(?:watch\s+on\s+|ver\s+en\s+)?netflix\s*$", re.I), "Netflix"),
    (re.compile(r"^\s*netflix\s*[|—–\-·:]\s*", re.I), "Netflix"),
    (re.compile(r"\s*[|—–\-·:]\s*(?:watch\s+on\s+|ver\s+en\s+)?(?:amazon\s+)?prime\s+video\s*$", re.I), "Prime Video"),
    (re.compile(r"^\s*(?:amazon\s+)?prime\s+video\s*[|—–\-·:]\s*", re.I), "Prime Video"),
    (re.compile(r"\s*[|—–\-·:]\s*(?:watch\s+on\s+|ver\s+en\s+)?hbo\s+max\s*$", re.I), "Max"),
    (re.compile(r"\s*(?:\||(?:watch\s+on|ver\s+en))\s*max\s*$", re.I), "Max"),
    (re.compile(r"^\s*hbo\s+max\s*[|—–\-·:]\s*", re.I), "Max"),
    (re.compile(r"\s*[|—–\-·:]\s*(?:watch\s+on\s+|ver\s+en\s+)?star\s*(?:\+|plus)\s*$", re.I), "Star+"),
    (re.compile(r"\s*[|—–\-·:]\s*(?:watch\s+on\s+|ver\s+en\s+)?apple\s*tv\s*\+?\s*$", re.I), "Apple TV+"),
    (re.compile(r"^\s*apple\s*tv\s*\+?\s*[|—–\-·:]\s*", re.I), "Apple TV+"),
    (re.compile(r"\s*[|—–\-·:]\s*(?:watch\s+on\s+|ver\s+en\s+)?paramount\s*(?:\+|plus)\s*$", re.I), "Paramount+"),
    (re.compile(r"^\s*paramount\s*(?:\+|plus)\s*[|—–\-·:]\s*", re.I), "Paramount+"),
    (re.compile(r"\s*[|—–\-·:]\s*(?:watch\s+on\s+|ver\s+en\s+)?crunchyroll\s*$", re.I), "Crunchyroll"),
    (re.compile(r"^\s*crunchyroll\s*[|—–\-·:]\s*", re.I), "Crunchyroll"),
    (re.compile(r"\s*[|—–\-·:]\s*(?:watch\s+on\s+|ver\s+en\s+)?hulu\s*$", re.I), "Hulu"),
    (re.compile(r"\s*[|—–\-·:]\s*(?:watch\s+on\s+|ver\s+en\s+)?peacock\s*$", re.I), "Peacock"),
    (re.compile(r"\s*[|—–\-·:]\s*(?:watch\s+on\s+|ver\s+en\s+)?pluto\s*tv\s*$", re.I), "Pluto TV"),
    (re.compile(r"\s*(?:\||(?:watch\s+on|ver\s+en))\s*(?:rakuten\s+)?viki\s*$", re.I), "Viki"),
    (re.compile(r"\s*(?:\||(?:watch\s+on|ver\s+en))\s*vix\s*$", re.I), "ViX"),
    (re.compile(r"\s*[|—–\-·:]\s*(?:watch\s+on\s+|ver\s+en\s+)?mercado\s+play\s*$", re.I), "Mercado Play"),
    (re.compile(r"\s*(?:\||(?:watch\s+on|ver\s+en))\s*mubi\s*$", re.I), "MUBI"),
    (re.compile(r"\s*[|—–\-·:]\s*plex\s*$", re.I), "Plex"),
    (re.compile(r"\s*[|—–\-·:]\s*jellyfin\s*$", re.I), "Jellyfin"),
    (re.compile(r"\s*[|—–\-·:]\s*stremio\s*$", re.I), "Stremio"),
    (re.compile(r"\s*[|—–\-·:]\s*(?:cuevana\d*|pelisplus\w*|animeflv|jkanime|hianime|aniwatch)\s*$", re.I), "Streaming"),
]

_APP_VIDEO_SERVICES: list[tuple[str, str]] = [
    ("disney", "Disney+"),
    ("netflix", "Netflix"),
    ("amazonvideo", "Prime Video"),
    ("primevideo", "Prime Video"),
    ("crunchyroll", "Crunchyroll"),
    ("appletv", "Apple TV+"),
    ("paramount", "Paramount+"),
    ("stremio", "Stremio"),
    ("plex", "Plex"),
    ("jellyfin", "Jellyfin"),
    ("emby", "Emby"),
    ("kodi", "Kodi"),
    ("vlc", ""),
    ("mpv", ""),
    ("potplayer", ""),
    ("mpc-hc", ""),
    ("mpc-be", ""),
]

_GENERIC_STREAMING_TITLES = frozenset({
    "disney", "disney+", "disney plus", "netflix", "prime video", "amazon prime",
    "amazon prime video", "max", "hbo max", "star+", "star plus", "apple tv",
    "apple tv+", "paramount+", "paramount plus", "crunchyroll", "hulu", "peacock",
    "pluto tv", "viki", "vix", "mercado play", "mubi", "plex", "jellyfin", "stremio",
    "home", "inicio", "browse", "explorar", "search", "buscar", "profiles", "perfiles",
    "who s watching", "quien esta viendo", "my list", "mi lista", "watchlist",
    "movies", "peliculas", "series", "originals", "originales", "watch", "ver",
    "video", "player", "reproductor", "streaming", "live", "en vivo",
})

_NON_MUSIC_APPS = (
    "riot", "discord", "teams", "zoom", "slack", "obs", "steam", "epicgames",
    "battlenet", "explorer", "phonebox",
)

_RE_LEADING_WATCH = re.compile(r"^(?:ver|watch|mira|mirar|stream|reproducir)\s+", re.I)
_RE_TRAILING_STREAM_NOISE = re.compile(
    r"\s*(?:\bstreaming\s+online\b|\bonline\s+gratis\b|\ben\s+l[ií]nea\b|\bfull\s+episodes?\b|"
    r"\bepisodios?\s+completos?\b|\bsub\s+espa[nñ]ol\b|\bespa[nñ]ol\s+latino\b|\bonline\b)\s*$",
    re.I,
)
_RE_VIDEO_EXT = re.compile(r"\.(?:mkv|mp4|avi|mov|wmv|webm|m4v)$", re.I)
_RE_EPISODE_TAG = re.compile(
    r"(?:[\s\-–—:|(]+)(?:(?P<se>[sStT]\d{1,2}\s*[:.\-x]?\s*[eE]\d{1,3})|"
    r"(?P<nx>\d{1,2}x\d{1,3})|"
    r"(?:temporada|season)\s*\d{1,2}(?:\s*[,:\-·]?\s*(?:episodio|episode|cap[ií]?tulo?|cap\.?)\s*\d{1,3})?|"
    r"(?:episodio|episode|cap[ií]?tulo?|cap\.?)\s*\d{1,3})\b.*$",
    re.I,
)
_RE_RELEASE_TAGS = re.compile(
    r"[\s._\-\(\[]+(?:2160p|1080p|720p|480p|4k|uhd|hdr\d*|web[\-\s]?dl|webrip|bluray|bdrip|hdrip|dvdrip|"
    r"x264|x265|h\.?264|h\.?265|hevc|av1|aac|ddp?\d(?:\.\d)?|atmos|dual|latino|castellano|multi)\b.*$",
    re.I,
)
_RE_YEAR_PAREN = re.compile(r"\s*[\(\[]\s*((?:19|20)\d{2})\s*[\)\]]\s*$")


def parse_media_for_art(
    app: str, title: str, artist: str, album: str, dur_ms: int
) -> dict[str, Any] | None:
    """Classify an art-less media item into a structured artwork lookup request."""
    raw_title = (title or "").strip()
    raw_artist = (artist or "").strip()
    app_low = (app or "").lower()
    if not raw_title:
        return None

    service = ""
    working = raw_title
    matched_service = False
    for pat, svc_name in _STREAMING_SERVICE_PATTERNS:
        if pat.search(working):
            working = pat.sub("", working).strip()
            service = svc_name
            matched_service = True
            break

    is_video_app = False
    if not matched_service:
        for app_tok, svc_name in _APP_VIDEO_SERVICES:
            if app_tok in app_low:
                is_video_app = True
                if svc_name:
                    service = svc_name
                break

    has_video_ext = bool(_RE_VIDEO_EXT.search(working))
    if has_video_ext:
        working = _RE_VIDEO_EXT.sub("", working).strip()
        if "." in working and " " not in working:
            working = working.replace(".", " ").strip()
        elif working.count(".") >= 3 and working.count(" ") <= 1:
            working = working.replace(".", " ").strip()

    episode_label = ""
    ep_m = _RE_EPISODE_TAG.search(working)
    if ep_m:
        raw_ep = (ep_m.group("se") or ep_m.group("nx") or "").upper().replace(" ", "")
        episode_label = raw_ep
        working = working[: ep_m.start()].strip()

    is_video = matched_service or is_video_app or has_video_ext or bool(ep_m)

    if is_video:
        if matched_service:
            working = _RE_LEADING_WATCH.sub("", working).strip()
            working = _RE_TRAILING_STREAM_NOISE.sub("", working).strip()
        working = _RE_RELEASE_TAGS.sub("", working).strip()
        hint_year: int | None = None
        ym = _RE_YEAR_PAREN.search(working)
        if ym:
            hint_year = int(ym.group(1))
            working = working[: ym.start()].strip()
        working = working.strip(" -–—|:·")
        if len(working) < 2 or _norm(working) in _GENERIC_STREAMING_TITLES:
            return None
        return {
            "kind": "video",
            "query": working,
            "clean_title": working,
            "service": service,
            "episode": episode_label,
            "hint_year": hint_year,
        }

    # Optional music fallback (only when artist is present, reasonable song duration, and not a game/chat app)
    if raw_artist and (dur_ms <= 0 or dur_ms <= 900_000):
        if any(tok in app_low for tok in _NON_MUSIC_APPS):
            return None
        clean_t = _clean_title(raw_title)
        primary_a = _primary_artist(raw_artist)
        if len(clean_t) >= 2 and len(primary_a) >= 2:
            return {
                "kind": "music",
                "query": clean_t,
                "artist": primary_a,
                "clean_title": "",
                "service": "",
                "episode": "",
                "hint_year": None,
            }

    return None


def _media_art_cache_path(parsed: dict[str, Any]) -> Path:
    key = "|".join([
        str(parsed.get("kind") or ""),
        _norm(parsed.get("query") or ""),
        _norm(parsed.get("artist") or ""),
        str(parsed.get("hint_year") or ""),
    ])
    h = hashlib.sha1(key.encode("utf-8")).hexdigest()[:16]
    return MEDIA_ART_CACHE_DIR / f"{h}.json"


def _download_data_uri(urls: list[str], max_bytes: int = MAX_MEDIA_ART_RAW_BYTES) -> str:
    for url in urls:
        if not url:
            continue
        st, raw, ctype = http_bytes(url, timeout=8.0, user_agent=BROWSER_USER_AGENT)
        if st == 200 and 500 <= len(raw) <= max_bytes:
            mime = (ctype or "image/jpeg").split(";")[0].strip() or "image/jpeg"
            if not mime.startswith("image/"):
                continue
            return f"data:{mime};base64,{base64.b64encode(raw).decode('ascii')}"
    return ""


def _itunes_size_variants(url: str) -> list[str]:
    if not url:
        return []
    out: list[str] = []
    for sz in ("300x300bb", "250x250bb", "200x200bb"):
        if "100x100bb" in url:
            u = url.replace("100x100bb", sz)
        else:
            u = re.sub(r"\d+x\d+bb", sz, url)
        if u not in out:
            out.append(u)
    return out


def _imdb_size_variants(url: str) -> list[str]:
    if not url:
        return []
    base = re.sub(r"\._V1_.*$", "", url)
    base = re.sub(r"\.(?:jpg|jpeg|png)$", "", base, flags=re.I)
    return [
        f"{base}._V1_QL75_UX300_.jpg",
        f"{base}._V1_QL75_UX240_.jpg",
        f"{base}._V1_QL75_UX180_.jpg",
    ]


def _lookup_imdb_title(query: str, hint_year: int | None) -> dict[str, Any] | None:
    url = "https://v3.sg.media-imdb.com/suggestion/x/" + urllib.parse.quote(query) + ".json"
    try:
        st, data, _ = http_json(url, headers={"User-Agent": BROWSER_USER_AGENT}, timeout=7.0)
    except Exception:
        return None
    if st != 200 or not isinstance(data, dict):
        return None
    valid_qids = {"tvSeries", "tvMiniSeries", "movie", "tvMovie", "tvSpecial", "short", ""}
    items = [
        x for x in (data.get("d") or [])
        if isinstance(x, dict)
        and str(x.get("id") or "").startswith("tt")
        and isinstance(x.get("i"), dict)
        and x["i"].get("imageUrl")
        and str(x.get("qid") or "") in valid_qids
    ]
    if not items:
        return None
    if hint_year:
        for cand in items[:5]:
            cy = cand.get("y")
            if isinstance(cy, int) and abs(cy - hint_year) <= 1:
                return cand
    return items[0]


def _lookup_itunes_tv_art(queries: list[str]) -> tuple[str, int | None]:
    seen: set[str] = set()
    for q in queries:
        nq = _norm(q)
        if not nq or nq in seen:
            continue
        seen.add(nq)
        params = urllib.parse.urlencode({
            "term": q,
            "media": "tvShow",
            "entity": "tvSeason",
            "country": "US",
            "limit": 5,
        })
        try:
            st, data, _ = http_json(f"https://itunes.apple.com/search?{params}", timeout=7.0)
        except Exception:
            continue
        if st != 200 or not isinstance(data, dict):
            continue
        for item in data.get("results") or []:
            if not isinstance(item, dict):
                continue
            art_url = item.get("artworkUrl100") or ""
            if not art_url:
                continue
            an = _norm(item.get("artistName") or "")
            if an == nq:
                uri = _download_data_uri(_itunes_size_variants(art_url))
                if uri:
                    cid = item.get("collectionId")
                    return uri, int(cid) if isinstance(cid, int) else None
    return "", None


def _parse_runtime_ms(runtime_str: str) -> int:
    """Parse runtime strings like '21 min', '97 min', '1h 37m' into milliseconds."""
    s = (runtime_str or "").strip().lower()
    if not s:
        return 0
    hm = re.search(r"(\d+)\s*h(?:ours?|r)?(?:\s*(\d+)\s*m)?", s)
    if hm:
        hrs = int(hm.group(1))
        mins = int(hm.group(2) or 0)
        total_min = hrs * 60 + mins
        return total_min * 60_000 if 1 <= total_min <= 600 else 0
    mm = re.search(r"(\d+)\s*m", s)
    if mm:
        mins = int(mm.group(1))
        return mins * 60_000 if 1 <= mins <= 600 else 0
    if s.isdigit():
        mins = int(s)
        return mins * 60_000 if 1 <= mins <= 600 else 0
    return 0


def _lookup_cinemeta_runtime_ms(imdb_id: str, is_movie: bool) -> int:
    if not imdb_id or not imdb_id.startswith("tt"):
        return 0
    kind = "movie" if is_movie else "series"
    url = f"https://v3-cinemeta.strem.io/meta/{kind}/{imdb_id}.json"
    try:
        st, data, _ = http_json(url, headers={"User-Agent": BROWSER_USER_AGENT}, timeout=6.0)
    except Exception:
        return 0
    if st != 200 or not isinstance(data, dict):
        return 0
    meta = data.get("meta")
    if not isinstance(meta, dict):
        return 0
    return _parse_runtime_ms(str(meta.get("runtime") or ""))


def _lookup_itunes_episode_runtime_ms(collection_id: int | None) -> int:
    if not collection_id:
        return 0
    try:
        st, data, _ = http_json(
            f"https://itunes.apple.com/lookup?id={collection_id}&entity=tvEpisode&limit=10",
            timeout=6.0,
        )
    except Exception:
        return 0
    if st != 200 or not isinstance(data, dict):
        return 0
    durs = sorted(
        int(r["trackTimeMillis"])
        for r in (data.get("results") or [])
        if isinstance(r, dict)
        and r.get("wrapperType") == "track"
        and isinstance(r.get("trackTimeMillis"), (int, float))
        and 60_000 <= r["trackTimeMillis"] <= 14_400_000
    )
    return durs[len(durs) // 2] if durs else 0


def _lookup_tvmaze_art(query: str) -> tuple[str, int | None, int]:
    params = urllib.parse.urlencode({"q": query})
    try:
        st, data, _ = http_json(f"https://api.tvmaze.com/singlesearch/shows?{params}", timeout=7.0)
    except Exception:
        return "", None, 0
    if st != 200 or not isinstance(data, dict):
        return "", None, 0
    img = data.get("image")
    uri = ""
    if isinstance(img, dict):
        url = img.get("medium") or img.get("original") or ""
        if url:
            uri = _download_data_uri([url])
    yr = None
    prem = str(data.get("premiered") or "")
    if len(prem) >= 4 and prem[:4].isdigit():
        yr = int(prem[:4])
    rt = data.get("averageRuntime") or data.get("runtime")
    est_ms = 0
    if isinstance(rt, (int, float)) and 5 <= rt <= 300:
        # Streaming originals (webChannel) report real ad-free length; broadcast slots include ~25% ads
        if data.get("webChannel") and not data.get("network"):
            est_ms = int(rt * 60_000)
        elif rt == 30:
            est_ms = 22 * 60_000
        elif rt == 60:
            est_ms = 44 * 60_000
        else:
            est_ms = int(rt * 60_000)
    return uri, yr, est_ms


def _lookup_itunes_music_art(title: str, artist: str) -> str:
    nt = _norm(title)
    na = _norm(artist)
    params = urllib.parse.urlencode({
        "term": f"{artist} {title}",
        "media": "music",
        "entity": "song",
        "limit": 5,
    })
    try:
        st, data, _ = http_json(f"https://itunes.apple.com/search?{params}", timeout=7.0)
    except Exception:
        return ""
    if st != 200 or not isinstance(data, dict):
        return ""
    for item in data.get("results") or []:
        if not isinstance(item, dict):
            continue
        art_url = item.get("artworkUrl100") or ""
        if not art_url:
            continue
        ct = _norm(_clean_title(item.get("trackName") or ""))
        ca = _norm(_primary_artist(item.get("artistName") or ""))
        title_ok = bool(nt and ct and (ct == nt or nt in ct or ct in nt))
        artist_ok = bool(na and ca and (ca == na or na in ca or ca in na))
        if title_ok and artist_ok:
            uri = _download_data_uri(_itunes_size_variants(art_url))
            if uri:
                return uri
    return ""


def fetch_media_art(
    app: str, title: str, artist: str, album: str, dur_ms: int
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Resolve fallback cover art when Windows SMTC provides no thumbnail (artId == 0).

    Returns (parsed_info, art_result_or_none).
    """
    parsed = parse_media_for_art(app, title, artist, album, dur_ms)
    if not parsed:
        return None, None

    cpath = _media_art_cache_path(parsed)
    cached_entry: dict[str, Any] | None = None
    if cpath.exists():
        try:
            cached = json.loads(cpath.read_text(encoding="utf-8"))
            age = time.time() - float(cached.get("_cachedAt") or 0)
            ttl = 6 * 3600 if not cached.get("uri") else 30 * 86400
            has_schema = parsed["kind"] != "video" or ("estDurMs" in cached)
            if age < ttl and has_schema:
                cached_entry = cached
        except Exception:
            pass

    if cached_entry is None:
        uri = ""
        aspect = "square"
        source = ""
        year: int | None = parsed.get("hint_year")
        est_dur_ms = 0

        if parsed["kind"] == "video":
            query = parsed["query"]
            imdb_item = _lookup_imdb_title(query, parsed.get("hint_year"))
            imdb_id = str((imdb_item or {}).get("id") or "")
            qid = str((imdb_item or {}).get("qid") or "")
            canonical = str((imdb_item or {}).get("l") or "")
            if isinstance((imdb_item or {}).get("y"), int):
                year = imdb_item["y"]

            is_movie = qid in ("movie", "tvMovie", "short")
            itunes_cid: int | None = None
            if not is_movie:
                tv_queries = [query]
                if canonical and _norm(canonical) != _norm(query):
                    tv_queries.append(canonical)
                uri, itunes_cid = _lookup_itunes_tv_art(tv_queries)
                if uri:
                    aspect = "square"
                    source = "itunes-tv"

            if not uri and imdb_item:
                imdb_url = str((imdb_item.get("i") or {}).get("imageUrl") or "")
                uri = _download_data_uri(_imdb_size_variants(imdb_url))
                if uri:
                    aspect = "poster"
                    source = "imdb"

            # Resolve typical ad-free episode / movie duration for players with durMs == 0 (e.g. Disney+ MSE)
            if imdb_id:
                est_dur_ms = _lookup_cinemeta_runtime_ms(imdb_id, is_movie)
            if not est_dur_ms and itunes_cid:
                est_dur_ms = _lookup_itunes_episode_runtime_ms(itunes_cid)

            if (not uri or not est_dur_ms) and not is_movie:
                tm_uri, tm_yr, tm_rt = _lookup_tvmaze_art(canonical or query)
                if not uri and tm_uri:
                    uri = tm_uri
                    aspect = "poster"
                    source = "tvmaze"
                if not year and tm_yr:
                    year = tm_yr
                if not est_dur_ms and tm_rt:
                    est_dur_ms = tm_rt
        elif parsed["kind"] == "music":
            uri = _lookup_itunes_music_art(parsed["query"], parsed["artist"])
            if uri:
                aspect = "square"
                source = "itunes-music"

        cached_entry = {
            "v": 2,
            "uri": uri,
            "aspect": aspect,
            "source": source,
            "year": year,
            "estDurMs": est_dur_ms,
            "_cachedAt": time.time(),
        }
        try:
            cpath.write_text(json.dumps(cached_entry, ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass

    if not cached_entry.get("uri"):
        return parsed, None

    subtitle = ""
    if parsed["kind"] == "video":
        parts = []
        if parsed.get("service"):
            parts.append(parsed["service"])
        if parsed.get("episode"):
            parts.append(parsed["episode"])
        elif cached_entry.get("year"):
            parts.append(str(cached_entry["year"]))
        subtitle = " · ".join(parts)

    return parsed, {
        "uri": cached_entry["uri"],
        "aspect": cached_entry.get("aspect", "square"),
        "source": cached_entry.get("source", ""),
        "cleanTitle": parsed.get("clean_title", ""),
        "subtitle": subtitle,
        "estDurMs": int(cached_entry.get("estDurMs") or 0),
    }


# ---------------------------------------------------------------------------
# Active AI detector (pure Win32 ctypes, zero subprocess overhead)
# ---------------------------------------------------------------------------

_TH32CS_SNAPPROCESS = 0x00000002
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value


class _PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", wintypes.LONG),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", wintypes.WCHAR * 260),
    ]


_BROWSER_EXES = frozenset({
    "opera.exe",
    "chrome.exe",
    "msedge.exe",
    "firefox.exe",
    "brave.exe",
    "vivaldi.exe",
    "arc.exe",
})

_TERMINAL_EXES = frozenset({
    "windowsterminal.exe",
    "powershell.exe",
    "pwsh.exe",
    "cmd.exe",
    "conhost.exe",
    "wezterm-gui.exe",
    "alacritty.exe",
})

_RE_BROWSER_CODEX = re.compile(r"(^|[-–—|·]\s*)(chatgpt|openai codex|codex)(\s*[-–—|·]|$)", re.I)
_RE_BROWSER_CLAUDE = re.compile(r"(^|[-–—|·]\s*)claude(\s*[-–—|·]|$)", re.I)
_RE_BROWSER_GROK = re.compile(r"(^|[-–—|·]\s*)grok(\s*[-–—|·/]|$)", re.I)


class ActiveAiTracker:
    """Detects which AI tool the user is currently working with on Windows.

    Tracks visible AI desktop apps (Antigravity, Codex/ChatGPT, Claude), interactive
    AI CLIs (excluding background quota probes spawned by PhoneBoxAgent.exe), and
    active AI browser tabs (excluding YouTube videos). Keeps the most-recently-focused
    still-running AI as ``active``; when no AI is open, ``active`` is ``None``.
    """

    def __init__(self, poll_sec: float = 1.5) -> None:
        self.poll_sec = poll_sec
        self._last_poll = 0.0
        self._last_focus_ts: dict[str, float] = {}
        self._last_pushed: tuple[str | None, tuple[str, ...]] | None = None
        self._last_run_id: str | None = None
        self._user32 = ctypes.windll.user32
        self._kernel32 = ctypes.windll.kernel32
        self._wndenum_t = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _pid_exe_path(self, pid: int) -> str:
        if pid <= 0:
            return ""
        handle = self._kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return ""
        try:
            buf = ctypes.create_unicode_buffer(1024)
            size = wintypes.DWORD(len(buf))
            if self._kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                return buf.value
            return ""
        finally:
            self._kernel32.CloseHandle(handle)

    def _snapshot_processes(self) -> dict[int, tuple[str, int]]:
        procs: dict[int, tuple[str, int]] = {}
        snap = self._kernel32.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
        if not snap or snap == _INVALID_HANDLE_VALUE:
            return procs
        try:
            entry = _PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
            ok = self._kernel32.Process32FirstW(snap, ctypes.byref(entry))
            while ok:
                procs[int(entry.th32ProcessID)] = (
                    entry.szExeFile.lower(),
                    int(entry.th32ParentProcessID),
                )
                ok = self._kernel32.Process32NextW(snap, ctypes.byref(entry))
        finally:
            self._kernel32.CloseHandle(snap)
        return procs

    @staticmethod
    def _classify_window(exe_name: str, title: str) -> str | None:
        if exe_name == "antigravity.exe":
            return "antigravity"
        if exe_name in ("codex.exe", "chatgpt.exe"):
            return "codex"
        if exe_name == "claude.exe":
            return "claude"
        if exe_name in _BROWSER_EXES and title:
            low = title.lower()
            if "youtube" not in low:
                if _RE_BROWSER_CODEX.search(title):
                    return "codex"
                if _RE_BROWSER_CLAUDE.search(title):
                    return "claude"
                if _RE_BROWSER_GROK.search(title):
                    return "grok"
        if exe_name in _TERMINAL_EXES and title:
            if title.startswith("✳") or "claude code" in title.lower():
                return "claude"
            if "openai codex" in title.lower():
                return "codex"
        return None

    def _window_info(self, hwnd: int, procs: dict[int, tuple[str, int]]) -> tuple[int, str, str]:
        if not hwnd:
            return 0, "", ""
        pid_val = wintypes.DWORD()
        self._user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid_val))
        pid = int(pid_val.value)
        if pid <= 0:
            return 0, "", ""
        length = self._user32.GetWindowTextLengthW(hwnd)
        title = ""
        if length > 0:
            buf = ctypes.create_unicode_buffer(length + 1)
            self._user32.GetWindowTextW(hwnd, buf, length + 1)
            title = buf.value
        exe_name = procs.get(pid, ("", 0))[0]
        if not exe_name:
            path = self._pid_exe_path(pid)
            exe_name = os.path.basename(path).lower() if path else ""
        return pid, exe_name, title

    def detect(self) -> tuple[str | None, list[str], str | None]:
        now = time.time()
        procs = self._snapshot_processes()
        agent_pids = {pid for pid, (exe, _) in procs.items() if exe == "phoneboxagent.exe"}

        def is_agent_descendant(pid: int) -> bool:
            cur = pid
            for _ in range(8):
                if cur in agent_pids:
                    return True
                info = procs.get(cur)
                if not info:
                    return False
                nxt = info[1]
                if nxt <= 0 or nxt == cur:
                    return False
                cur = nxt
            return False

        running: set[str] = set()

        # 1. Visible top-level windows (covers GUI desktop apps + active browser/terminal tabs)
        def enum_cb(hwnd: int, _lparam: int) -> bool:
            if self._user32.IsWindowVisible(hwnd):
                pid, exe_name, title = self._window_info(hwnd, procs)
                if title and exe_name and not is_agent_descendant(pid):
                    ai = self._classify_window(exe_name, title)
                    if ai:
                        running.add(ai)
            return True

        self._user32.EnumWindows(self._wndenum_t(enum_cb), 0)

        # 2. Interactive CLI processes (strictly ignoring PhoneBoxAgent quota probes & MSIX desktop helpers)
        for pid, (exe_name, _) in procs.items():
            if exe_name not in ("agy.exe", "codex.exe", "claude.exe"):
                continue
            if is_agent_descendant(pid):
                continue
            if exe_name == "agy.exe":
                running.add("antigravity")
                continue
            path_low = self._pid_exe_path(pid).lower()
            if exe_name == "codex.exe":
                if "windowsapps\\openai.codex" not in path_low:
                    running.add("codex")
            elif exe_name == "claude.exe":
                if "windowsapps\\claude" not in path_low:
                    running.add("claude")

        # 3. Foreground window determines the most-recently-worked-with AI
        fg_ai: str | None = None
        fg_hwnd = self._user32.GetForegroundWindow()
        if fg_hwnd:
            fg_pid, fg_exe, fg_title = self._window_info(fg_hwnd, procs)
            if fg_exe and not is_agent_descendant(fg_pid):
                fg_ai = self._classify_window(fg_exe, fg_title)
                if fg_ai:
                    running.add(fg_ai)
                    self._last_focus_ts[fg_ai] = now

        # Prune closed AIs and timestamp newly opened AIs
        for stale in [k for k in self._last_focus_ts if k not in running]:
            del self._last_focus_ts[stale]
        for ai in running:
            if ai not in self._last_focus_ts:
                self._last_focus_ts[ai] = now

        order = sorted(running, key=lambda ai: self._last_focus_ts.get(ai, 0.0), reverse=True)
        active = order[0] if order else None
        return active, order, fg_ai

    def tick(self, run_id: str | None) -> None:
        now = time.time()
        agent_restarted = bool(run_id and run_id != self._last_run_id)
        if not agent_restarted and (now - self._last_poll) < self.poll_sec:
            return
        self._last_poll = now
        active, order, fg_ai = self.detect()
        sig = (active, tuple(order))
        if not agent_restarted and sig == self._last_pushed:
            return
        payload = {
            "v": 1,
            "active": active,
            "running": order,
            "focused": fg_ai,
            "ts": int(now * 1000),
        }
        if push_to_phonebox("pb_active_ai", payload):
            self._last_pushed = sig
            self._last_run_id = run_id
            log.info("Pushed active AI: active=%s running=%s focused=%s", active, order, fg_ai)


# ---------------------------------------------------------------------------
# Main daemon loop
# ---------------------------------------------------------------------------

def main() -> None:
    try:
        LOCK_PATH.write_text(str(os.getpid()), encoding="utf-8")
    except Exception:
        pass

    log.info("PhoneBox Hybrid Karaoke Lyrics Bridge started (PID %d)", os.getpid())
    spotify = SpotifyClient()
    active_ai = ActiveAiTracker(poll_sec=1.5)

    last_pushed_key = ""
    last_art_key = ""
    last_media_art_sig: tuple[str, str, str, str] | None = None
    last_media_art_pushed = False
    last_run_id = ""
    last_spotify_poll = 0.0
    remote_active = False

    def clear_media_art() -> None:
        nonlocal last_media_art_pushed
        if last_media_art_pushed:
            push_to_phonebox("pb_media_art", {"v": 1, "app": "", "title": "", "artist": "", "uri": ""})
            last_media_art_pushed = False

    while True:
        try:
            st_code, state, _ = http_json(f"{PHONEBOX_API}/api/state", timeout=3.0)
            if st_code != 200 or not isinstance(state, dict):
                time.sleep(2.5)
                continue

            run_id = str(((state.get("pc") or {}).get("runId")) or "")
            if run_id and run_id != last_run_id:
                if last_run_id:
                    log.info("PhoneBoxAgent restarted (runId=%s); resetting push caches.", run_id)
                last_run_id = run_id
                last_pushed_key = ""
                last_art_key = ""
                last_media_art_sig = None
                last_media_art_pushed = False

            try:
                active_ai.tick(run_id)
            except Exception as e:
                log.warning("Active AI check failed: %s", e)

            media = state.get("media")
            pc_has_track = isinstance(media, dict) and bool(media.get("title"))

            if pc_has_track:
                remote_active = False
                app = str(media.get("app") or "")
                title = str(media.get("title") or "").strip()
                artist = str(media.get("artist") or "").strip()
                album = str(media.get("album") or "").strip()
                dur_ms = int(media.get("durMs") or 0)
                art_id = int(media.get("artId") or 0)
                key = track_key_of(app, title, artist, dur_ms)

                # Fallback artwork for streaming platforms / art-less players (when SMTC artId == 0)
                parsed_for_art: dict[str, Any] | None = None
                if art_id == 0:
                    art_sig = (app, title, artist, album)
                    if art_sig != last_media_art_sig:
                        last_media_art_sig = art_sig
                        parsed_for_art, art_res = fetch_media_art(app, title, artist, album, dur_ms)
                        if art_res and art_res.get("uri"):
                            art_payload = {
                                "v": 1,
                                "app": app,
                                "title": title,
                                "artist": artist,
                                "key": key,
                                "uri": art_res["uri"],
                                "aspect": art_res.get("aspect", "square"),
                                "cleanTitle": art_res.get("cleanTitle", ""),
                                "subtitle": art_res.get("subtitle", ""),
                                "source": art_res.get("source", ""),
                                "estDurMs": int(art_res.get("estDurMs") or 0),
                            }
                            if push_to_phonebox("pb_media_art", art_payload):
                                last_media_art_pushed = True
                                log.info(
                                    "Pushed fallback art (%s/%s, %dB, estDur=%dm) for %s",
                                    art_payload["source"],
                                    art_payload["aspect"],
                                    len(art_payload["uri"]),
                                    art_payload["estDurMs"] // 60_000,
                                    art_payload["cleanTitle"] or title,
                                )
                        else:
                            clear_media_art()
                else:
                    last_media_art_sig = None
                    clear_media_art()

                if key != last_pushed_key:
                    log.info("Track changed (PC/%s): %s - %s (%ds)", app, artist, title, dur_ms // 1000)

                    # Skip slow LRCLIB lyrics lookup for streaming TV/movies (no artist)
                    if parsed_for_art is None and art_id == 0:
                        parsed_for_art = parse_media_for_art(app, title, artist, album, dur_ms)
                    is_streaming_video = bool(parsed_for_art and parsed_for_art.get("kind") == "video" and not artist)

                    if is_streaming_video:
                        payload = {
                            "v": 1,
                            "key": key,
                            "status": "notfound",
                            "source": "video",
                            "wordSync": False,
                            "title": title,
                            "artist": artist,
                            "album": album,
                            "durMs": dur_ms,
                            "lines": [],
                            "plain": "",
                            "spotify": {"connected": spotify.enabled, "remote": False},
                        }
                        if push_to_phonebox("pb_lyrics", payload):
                            last_pushed_key = key
                        if last_art_key:
                            push_to_phonebox("pb_lyrics_art", {"key": "", "uri": ""})
                            last_art_key = ""
                        time.sleep(0.8)
                        continue

                    # Push immediate "loading" header so phone clears previous lyrics cleanly
                    push_to_phonebox("pb_lyrics", {
                        "v": 1,
                        "key": key,
                        "status": "loading",
                        "title": title,
                        "artist": artist,
                        "album": album,
                        "durMs": dur_ms,
                        "wordSync": False,
                        "lines": [],
                        "spotify": {"connected": spotify.enabled, "remote": False},
                    })

                    # Optional Spotify Web API single enrichment call on track change
                    sp_meta: dict[str, Any] = {"connected": spotify.enabled, "remote": False}
                    art_uri = ""
                    if spotify.enabled and "spotify" in app.lower():
                        player = spotify.get_player()
                        item = (player or {}).get("item") if isinstance(player, dict) else None
                        if isinstance(item, dict) and item.get("name"):
                            sp_meta["id"] = item.get("id", "")
                            sp_meta["device"] = ((player or {}).get("device") or {}).get("name", "")
                            sp_meta["volume"] = ((player or {}).get("device") or {}).get("volume_percent")
                            images = (item.get("album") or {}).get("images") or []
                            art_uri = spotify.fetch_art_data_uri(images)
                            if not album:
                                album = (item.get("album") or {}).get("name", "")

                    # Fetch karaoke lyrics (word-synced preferred -> line-synced -> plain)
                    lyr = fetch_lyrics(title, artist, album, dur_ms)
                    payload = {
                        "v": 1,
                        "key": key,
                        "status": lyr.get("status", "notfound"),
                        "source": lyr.get("source", "lrclib"),
                        "wordSync": bool(lyr.get("wordSync")),
                        "title": title,
                        "artist": artist,
                        "album": album,
                        "durMs": dur_ms,
                        "lines": lyr.get("lines", []),
                        "plain": lyr.get("plain", ""),
                        "spotify": sp_meta,
                    }
                    if push_to_phonebox("pb_lyrics", payload):
                        last_pushed_key = key
                        log.info(
                            "Pushed lyrics (%s, wordSync=%s, lines=%d) for %s",
                            payload["status"], payload["wordSync"], len(payload["lines"]), title,
                        )

                    if art_uri:
                        push_to_phonebox("pb_lyrics_art", {"key": key, "uri": art_uri})
                        last_art_key = key
                    elif last_art_key:
                        push_to_phonebox("pb_lyrics_art", {"key": "", "uri": ""})
                        last_art_key = ""

                time.sleep(0.8)
                continue

            # No PC track active: clear PC fallback art immediately
            last_media_art_sig = None
            clear_media_art()

            # No PC track active: if Spotify Web API is authorized, check remote Spotify devices conservatively
            now = time.time()
            poll_interval = 4.0 if remote_active else 10.0
            if spotify.enabled and (now - last_spotify_poll) >= poll_interval:
                last_spotify_poll = now
                player = spotify.get_player()
                item = (player or {}).get("item") if isinstance(player, dict) else None
                if isinstance(item, dict) and item.get("name"):
                    remote_active = True
                    title = str(item.get("name") or "")
                    artists = ", ".join(a.get("name", "") for a in (item.get("artists") or []) if a.get("name"))
                    album = str((item.get("album") or {}).get("name") or "")
                    dur_ms = int(item.get("duration_ms") or 0)
                    pos_ms = int((player or {}).get("progress_ms") or 0)
                    playing = bool((player or {}).get("is_playing"))
                    dev = (player or {}).get("device") or {}
                    key = track_key_of("SpotifyRemote", title, artists, dur_ms)

                    lyr = fetch_lyrics(title, artists, album, dur_ms) if key != last_pushed_key else None
                    if lyr is None:
                        # Update remote playback clock without re-fetching lyrics
                        lyr = fetch_lyrics(title, artists, album, dur_ms)

                    payload = {
                        "v": 1,
                        "key": key,
                        "status": lyr.get("status", "notfound"),
                        "source": lyr.get("source", "lrclib"),
                        "wordSync": bool(lyr.get("wordSync")),
                        "title": title,
                        "artist": artists,
                        "album": album,
                        "durMs": dur_ms,
                        "lines": lyr.get("lines", []),
                        "plain": lyr.get("plain", ""),
                        "spotify": {
                            "connected": True,
                            "remote": True,
                            "id": item.get("id", ""),
                            "device": dev.get("name", "Spotify"),
                            "volume": dev.get("volume_percent"),
                            "playing": playing,
                            "posMs": pos_ms,
                            "ts": int(time.time() * 1000),
                        },
                    }
                    push_to_phonebox("pb_lyrics", payload)
                    if key != last_pushed_key:
                        last_pushed_key = key
                        images = (item.get("album") or {}).get("images") or []
                        art_uri = spotify.fetch_art_data_uri(images)
                        push_to_phonebox("pb_lyrics_art", {"key": key, "uri": art_uri})
                        last_art_key = key
                else:
                    if remote_active or last_pushed_key:
                        remote_active = False
                        last_pushed_key = ""
                        last_art_key = ""
                        push_to_phonebox("pb_lyrics", {"v": 1, "key": "", "status": "idle", "lines": [], "spotify": {"connected": spotify.enabled, "remote": False}})
                        push_to_phonebox("pb_lyrics_art", {"key": "", "uri": ""})

            time.sleep(1.0)
        except KeyboardInterrupt:
            log.info("Shutting down lyrics bridge.")
            break
        except Exception as e:
            log.exception("Bridge loop error: %s", e)
            time.sleep(3.0)


if __name__ == "__main__":
    main()
