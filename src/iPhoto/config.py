"""Default configuration values for iPhoto."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Mapping

# ``RECENTLY_DELETED_DIR_NAME`` stores the filesystem folder name that acts as
# the shared trash for the Basic Library.  The directory lives directly under
# the library root so assets removed from any album end up in a single
# collection, mirroring the behaviour users expect from other photo managers.
RECENTLY_DELETED_DIR_NAME: Final[str] = ".Trash"
WORK_DIR_NAME: Final[str] = ".iPhoto"
LEGACY_WORK_DIR_NAMES: Final[tuple[str, ...]] = (".iphoto",)
ALL_WORK_DIR_NAMES: Final[tuple[str, ...]] = (WORK_DIR_NAME, *LEGACY_WORK_DIR_NAMES)

DEFAULT_INCLUDE: Final[list[str]] = [
    (
        "**/*.{HEIC,heic,HEIF,heif,HEIFS,heifs,HEICF,heicf,"
        "JPG,jpg,JPEG,jpeg,PNG,png,TIFF,tiff,TIF,tif,BMP,bmp,"
        "GIF,gif,WEBP,webp,"
        "MOV,mov,MP4,mp4,M4V,m4v,QT,qt,AVI,avi,MKV,mkv,"
        "3GP,3gp,3G2,3g2,MTS,mts,M2TS,m2ts,TS,ts,WMV,wmv,FLV,flv,"
        "CR2,cr2,CR3,cr3,NEF,nef,NRW,nrw,ARW,arw,SRF,srf,SR2,sr2,"
        "ORF,orf,RW2,rw2,RAF,raf,PEF,pef,DNG,dng,RAW,raw,3FR,3fr,"
        "IIQ,iiq,RWL,rwl,SRW,srw,X3F,x3f,KDC,kdc,DCR,dcr,ERF,erf}"
    )
]
DEFAULT_EXCLUDE: Final[list[str]] = [
    *(f"**/{name}/**" for name in ALL_WORK_DIR_NAMES),
    "**/.DS_Store",
    "**/._*",
    f"**/{RECENTLY_DELETED_DIR_NAME}/**",
]
PAIR_TIME_DELTA_SEC: Final[float] = 5.0
LIVE_DURATION_PREFERRED: Final[tuple[float, float]] = (1.0, 3.5)
LOCK_EXPIRE_SEC: Final[int] = 30
THUMB_SIZES: Final[list[tuple[int, int]]] = [(256, 256), (512, 512)]

# Version of the scan metadata extraction pipeline.
#
# The incremental scan reuses an existing index row whenever the file's size and
# mtime are unchanged, which is what keeps startup scans fast. That optimisation
# also freezes metadata bugs: a row written by an older extractor keeps its wrong
# values forever, and neither a restart nor a rescan repaired it.
#
# Bump this number whenever extraction results change in a way that must reach
# existing libraries. A library stamped with an older version is re-extracted
# once, then stamped again.
SCANNER_METADATA_VERSION: Final[int] = 2

THUMBNAIL_SEEK_GUARD_SEC: Final[float] = 0.35

SCHEMA_DIR: Final[Path] = Path(__file__).resolve().parent / "schemas"
ALBUM_MANIFEST_NAMES: Final[list[str]] = [".iphoto.album.json", ".iPhoto/manifest.json"]
EXPORT_DIR_NAME: Final[str] = "exported"
ALL_PHOTOS_TITLE: Final[str] = "All Photos"

#: Stable identities for the collapsible section headers. The label shown in
#: the tree is translated; routing and selection compare these ids instead.
ALBUMS_SECTION_TITLE: Final[str] = "Albums"
PINNED_SECTION_TITLE: Final[str] = "Pinned"
# Title of the landing node shown at the top of the sidebar's Basic Library
# section. It is the default selection when the application starts, so it is
# shared between the sidebar, the gallery page and the navigation coordinator.
HOME_TITLE: Final[str] = "首页"

# ---------------------------------------------------------------------------
# UI interaction constants
# ---------------------------------------------------------------------------

LONG_PRESS_THRESHOLD_MS: Final[int] = 130
PREVIEW_WINDOW_DEFAULT_WIDTH: Final[int] = 640
PREVIEW_WINDOW_MUTED: Final[bool] = True
PREVIEW_WINDOW_CLOSE_DELAY_MS: Final[int] = 150
PREVIEW_WINDOW_CORNER_RADIUS: Final[int] = 18

# Maximum number of bytes to preload into memory for the active video. When the
# file on disk is smaller than this threshold the media controller will stream
# it from RAM to make seeking as responsive as possible — that is what makes a
# Live Photo loop restart without a hitch.
#
# The read happens synchronously on the GUI thread when a clip is opened, so the
# threshold used to be 128 MB: a 36 MB phone clip cost 22 ms of file read plus a
# full buffer copy *on every long press*, and 4K clips much more. Live Photo
# companions (the case this cache exists for) are a few megabytes, so 8 MB keeps
# the behaviour that matters and lets longer clips stream from disk instead.
VIDEO_MEMORY_CACHE_MAX_BYTES: Final[int] = 8 * 1024 * 1024

# When a video finishes playing we step backwards by this many milliseconds and
# pause so that the last frame remains visible instead of flashing to black.
VIDEO_COMPLETE_HOLD_BACKSTEP_MS: Final[int] = 80

# Play long-press video previews through the same GPU surface the detail player
# uses (``VideoArea`` / ``VideoRendererWidget``) instead of Qt's raster
# ``QGraphicsVideoItem``. Measured on a 4K clip, the raster surface presents at
# ~15 fps with 142 ms stalls (it converts and paints every frame on the GUI thread),
# while the GPU surface keeps the clip's 30 fps — that is the "stutters mid-playback"
# report. Set to false to fall back to the old surface.
PREVIEW_WINDOW_USE_GPU_SURFACE: Final[bool] = True

# Minimum interval between successive play_asset() calls.  Rapid key presses
# (e.g. holding an arrow key) are coalesced so that only the last requested
# row triggers the expensive load/play cycle.
PLAY_ASSET_DEBOUNCE_MS: Final[int] = 60

# Delay/animation timings for the floating playback controls.
PLAYER_CONTROLS_HIDE_DELAY_MS: Final[int] = 2000
PLAYER_FADE_IN_MS: Final[int] = 150
PLAYER_FADE_OUT_MS: Final[int] = 300

# Keyboard shortcuts bump the output volume by this fixed percentage so repeated presses
# feel predictable regardless of the current level.  Keeping the value here allows both the
# window and controller layers to reference a shared constant instead of hard-coding their
# own step size.
VOLUME_SHORTCUT_STEP: Final[int] = 5

# Seconds a SQLite connection waits for a lock held by another writer. Connections to
# the same database used to pass 2 s, 10 s or 30 s depending on which module opened
# them, so whether "database is locked" surfaced depended on the code path.
SQLITE_BUSY_TIMEOUT_S: Final[float] = 10.0

# People writes can be long (a batch insert of face crops), so they wait longer.
SQLITE_LONG_BUSY_TIMEOUT_S: Final[float] = 30.0

# --- Semantic search -------------------------------------------------------
# Similarity floor for CLIP results. Measured on a real library: the median
# similarity across all photos is ~0.195, so a floor of 0.2 admitted ~35% of the
# library. 0.24 keeps the head of the distribution. Overridable at runtime for
# tuning without a rebuild.
SEARCH_MIN_SIMILARITY: Final[float] = 0.24

# Upper bound on returned matches: the UI paginates, and a very broad query can
# otherwise match thousands of photos.
SEARCH_MAX_RESULTS: Final[int] = 300


@dataclass(frozen=True)
class SearchSettings:
    """Tunable semantic-search parameters, with environment overrides."""

    min_similarity: float = SEARCH_MIN_SIMILARITY
    max_results: int = SEARCH_MAX_RESULTS
    # None means "no explicit override": callers keep their own precision preset
    # (a brand-name query legitimately uses a stricter floor than the default).
    min_similarity_override: float | None = None

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> "SearchSettings":
        source = os.environ if environ is None else environ
        min_similarity = cls.min_similarity
        max_results = cls.max_results
        raw_sim = source.get("IPHOTO_SEARCH_MIN_SIM")
        override: float | None = None
        if raw_sim:
            try:
                min_similarity = float(raw_sim)
                override = min_similarity
            except ValueError:
                pass
        raw_max = source.get("IPHOTO_SEARCH_MAX_RESULTS")
        if raw_max:
            try:
                max_results = int(raw_max)
            except ValueError:
                pass
        return cls(
            min_similarity=min_similarity,
            max_results=max_results,
            min_similarity_override=override,
        )

