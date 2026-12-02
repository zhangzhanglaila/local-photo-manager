# 📋 Changelog

All notable changes to **iPhoto** are documented in this file. Entries below
v6.1.0 are retained as historical context from the upstream iPhotron project.

---

## Unreleased — Stability, Browsing Performance & Test Suite

*A hardening pass driven by user-visible lag and by a suite that could not be
trusted: 65 failing tests, intermittent native aborts, and state files written
into the photo folder.*

### Theme

- **Picking 浅色 / 深色 now answers the click.** Recolouring the application is
  synchronous on the GUI thread (~40 ms on an idle window, measured on the real
  widget tree), so on a busy window the click looked ignored: the 外观选项 kept the
  old colours and nothing moved until the palette change got its turn. The row now
  shows a small "正在切换…" spinner next to the combo. It is painted *before* the
  switch, which is deferred by one event-loop turn, so it is on screen while the
  window is blocked; a switch that finishes quickly takes the badge down again and
  never shows it for more than about two frames (measured: 39 ms click → applied →
  hidden; with a deliberately blocking switch, visible for its whole 947 ms).
  Programmatic index changes no longer fire the shared action either — that
  re-applied the theme and rewrote the settings file every time the window opened.
- **The landing page follows the theme.** `HomePage` was a fixed `#fbfaf8` sheet
  with a brown wordmark, so a dark window opened on a bright cream page (the first
  surface drawn at startup). It now derives the page, the wordmark and the tagline
  from the palette: `#fbfaf8` in light, `#252527` with a warm `#d7b98c` wordmark in
  dark. Regression test: `tests/ui/test_home_page_theme.py`.
- A styled widget whose sheet is rebuilt now repaints immediately. Rebuilding the
  sheet is not the same as repainting: the old pixels stayed in the backing store
  until something else marked the widget dirty, which read as "点了没反应" for a
  moment. The palette broadcast calls `update()` after the event.
- **Theme switches now reach every styled widget, not just the windows.** This was
  the root cause behind "点了浅色背景还是黑的" and its mirror image in dark mode.
  `QApplication.setPalette` only delivers `PaletteChange` to top-level windows and
  to widgets that carry no palette of their own, and *any* style sheet sets
  `WA_SetPalette` — so every styled widget inside a window was skipped. Measured
  with a plain `QWidget` + `setStyleSheet` nested two levels below a window: zero
  palette events, palette stuck at `#efefef`. `ThemeManager._apply_palette` now
  broadcasts the event to exactly those widgets after `setPalette`, so their
  handlers rebuild the sheets from the new palette. Measured on a parented
  `GalleryGridView`: under the old code the strip stayed `#151516` in a light
  window; now it follows `#f8f8f9` ↔ `#151516`, and the search field
  `#dfdfe1` ↔ `#303032`. Regression test: `tests/test_theme_switch_propagation.py`.
- The gallery strip beside the photos (where the timeline rail lives) kept the
  *other* theme's colour after a switch: light window with a dark strip, dark
  window with a light one. `GalleryGridView.changeEvent` was decorated
  `@staticmethod` while taking `(self, event)`, so Qt's call raised and the handler
  never ran; the viewport palette and the `QListView { background-color: ... }` rule
  therefore stayed at the colour they had when the view was created. The handler is
  a normal method again — necessary, but not sufficient on its own: the parented
  grid still got no event until the broadcast above existed.
- The timeline rail's own colours follow the theme too. Its track, ticks and year
  labels were fixed light-theme greys (`60, 60, 67` at 55/70/150 alpha), which are
  invisible on a dark window; `rail_colors()` now derives them from the palette
  (light grey on dark, dark grey on light, accent for the active year) and the
  labels sit one step stronger. Measured contrast against the window: light 1.91,
  dark 4.38.

- Switching to 浅色 while the settings window was open left it black. Its sheet is
  built from hex tokens chosen by an "is this dark?" test on `self.palette()`, and a
  styled window reports a colourless `Window` (the `background: transparent` rule
  makes Qt set one), so the test always answered "dark". The dialog now reads the
  *application* palette, rebuilds its sheet when the palette changes, and does the
  same for the switch and chevron glyphs that were tinted from `WindowText`.
  Measured: dark `#1C1C1E` ↔ light `#FFFFFF` on a theme switch while the window is
  open.

- The dark palette now fills every role a widget can ask for. `_apply_palette`
  used to override a dozen roles and leave the rest at Qt's *light* defaults, so
  in dark mode `palette(midlight)` was near-white: the search history chips glowed,
  the "最近搜索 / 清除 / 智能推荐" labels were drawn in the light theme's
  placeholder grey on a dark card (invisible), and the settings row in the sidebar
  hovered with `SIDEBAR_SELECTED_BACKGROUND` (`#ECECEC`, a light-theme constant)
  while the album rows - which take their highlight from the palette - looked
  right. `Mid`, `Midlight`, `Dark`, `Light`, `Shadow` and `PlaceholderText` are now
  derived from the theme for all three colour groups, and `Base` sits a step away
  from the window so input fields read as fields.
- The search field follows the theme. It was hard-coded to a translucent *black*
  fill (invisible on a dark window) and to a pure white background on focus, which
  in dark mode showed white text on white. The sheet is now regenerated from the
  palette on every theme change, and the focused state is the field surface plus
  the accent border instead of white.
- `palette(...)` values are no longer used in those two sheets: a role name Qt
  cannot resolve makes it drop the *entire* stylesheet without an error, which is
  how the popup ended up with the default light buttons. `css_colors(palette)`
  turns the palette into hex strings instead.
- The sidebar's settings row hovers with a 9 % tint of the text colour, the same
  weight as the album rows, instead of the flat light-theme grey.
- Measured in dark mode: the search field is `#303032` unfocused and `#151516`
  (plus the accent border) focused, the popup is 84 % card surface / 7 % chips /
  1 % text with no near-white patch left, and the settings-row hover is 19 levels
  of luminance above the window instead of 208.
- tests: the palette roles, the placeholder contrast and `css_colors()` output.

### Context menus

- Right-clicking the search box showed a black rectangle instead of the edit
  menu. `QLineEdit` raises that menu itself, so it never went through
  `apply_menu_style()`; with the header's palette it painted with a `#000000`
  window colour and no stylesheet (measured: mean lightness 9/255, against
  237/255 for the styled menu). `ThemedLineEdit` / `show_standard_context_menu()`
  now show the same styled menu as every other popup, and the search box no
  longer opens its suggestion dropdown on a right-click.
- The same menu is used for the location editor, the person-map search field,
  dialog text inputs, the face-name editor and the timeline spin edit, which had
  the identical black popup.

### Browsing performance

- Fixed the gallery reload loop that pinned the CPU: `_window_needs_reload()`
  applied its hysteresis margin unconditionally, and `handle_scan_chunk()`
  refreshed whenever the viewport started at row 0. Both now require an actual
  reason to reload, and scan-driven refreshes are coalesced (150 ms) and consumed
  once applied. Idle reloads went from ~11/s to 0; process CPU from ~19 cores to
  ~0.13 cores.
- Restored the intended cache window: loads now cover 200–1000 rows with one
  screen of look-behind and two of look-ahead instead of exactly the visible rows
  (`_compute_target_window` existed but was never called).
- The grid now reports its visible rows. The previous probe used
  `indexAt(viewport corners)`, which lands in icon spacing, so the store never
  learned that the viewport moved and scrolling fell back to one query per row.
- Painting no longer touches the database: `data()` reads `peek_asset()` and
  queues missing rows through `request_row()`; they repaint via `row_changed`.
- One wheel notch travels half as far (`WHEEL_STEP_RATIO = 0.5`, ~1.4 rows).

### Search ranking

- Results are no longer shown newest-first. The worker already ranked hits, but
  the gallery rebuilt the query as `AssetQuery(asset_ids=…)`, whose default
  `created_at DESC` order re-sorted everything by date — the ranking never
  reached the grid. Search now asks for `RELEVANCE_ORDER` and the query service
  keeps the given id order (paging included).
- The ranking itself is now explicit tiers instead of one numeric sort: photos
  whose recognised text contains the query (OCR) come first, then visual
  embedding matches, then reverse-geocoded place matches. The scores are not
  comparable — OCR confidence is a recognition score, cosine similarity is a
  visual one — so a numeric sort across sources was arbitrary. A photo that
  matches both text and image is listed once, as the text hit.

### Face scan / extra roots

- Fixed the People scan re-detecting the same ~1000 photos on **every** launch
  after adding extra folders (设置 → 图库). A rescan of the library root called
  `prune_index_scope()` with `read_all()`, i.e. it treated *the whole index* as
  its scope. Rows of extra roots are stored with absolute `rel` paths
  (`D:/activities/…`) and are never rediscovered by walking the library root, so
  every start deleted them — 1110 rows, of which 1044 photos. The following
  extra-root scan re-inserted them with `face_status = pending`, so the People
  worker re-ran detection on all 1044 (and their favourites/scan state went with
  them). The library-root prune is now limited to library-relative rows; extra
  roots keep their own, prefix-scoped prune.
- Pruning now logs how many rows it removed and under which scope, so an
  unexpected rescan can be traced to a scan scope from the log alone.

### Startup

- The splash now follows the WeFlow startup card the user pointed at: a card
  with a hairline progress line, a travelling gold dot, a large percentage, a
  letter-fill wordmark and a muted all-caps status line over the localised one.
  Both implementations were rebuilt: the Win32 card (painted before Qt loads)
  and the Qt fallback.
- **The card's type is a step larger.** The reference's own sizes (10 / 72 / 10 /
  11 / 15) read small on a 1.5x display, so every label went up ~10 %: header and
  status 11 px, wordmark 80 px, metadata 12 px, percentage 17 px with an 11 px
  sign. Rendered ink still lands in the right bands — header 57–64, wordmark
  158–217, status 245–252, hairline 336, percentage 353–364 — so the rhythm is
  unchanged, only the type grew. The Qt fallback follows the same step.
- **The card now floats.** It had no shadow at all: GDI cannot paint outside a
  window region and a plain popup has no per-pixel alpha, so the card sat on the
  desktop with a hard edge. The shadow is a second, *layered* window
  (`WS_EX_LAYERED`, click-through, no-activate) tucked directly below the card,
  holding one pre-blurred bitmap of the reference's stacked
  `0 12px 28px rgba(168,140,100,.12)` + `0 3px 10px rgba(168,140,100,.06)`
  (black at .45/.25 in the dark theme). Blurring it needs numpy, so it is built on
  a queued message *after* the card's first paint — importing numpy up front would
  have delayed the one frame this splash exists to show. Measured on the desktop:
  `#FAF9F7` just outside the left edge against `#FFFFFF` further out, and
  `#F7F4F1` below the card where the 12 px offset lands.
- **The card is the reference's size.** It was 640x380 with 40 px padding, which
  put every element closer to the border than the reference's 720x420 / 54 px
  layout: the header sat 6.8 % of the height from the top edge instead of 14 %.
  All metrics are named constants now, and the rendered ink lands where the
  reference's flex layout puts it: header rows 57–63, wordmark 155–208, status
  245–251, hairline 336, metadata 352–362 (720x420). The Qt fallback splash follows
  the same numbers.
- Three details of that reference were still missing from the Win32 card, and they
  are the ones that make it feel crafted rather than drawn:
  - **The ambient halo breathes.** The reference fades its glow on a nine-second
    cycle; ours was painted once and never moved. The gradient and border now live
    in their own layer and the glow is alpha-blended on top of a copy of it, so the
    halo swells between 45 % and 100 % of its strength without rebuilding the card.
    Measured on the window: a point inside the halo moves `#F3F0EB` ↔ `#F6F4F2`.
  - **The percentage carries the gold ramp.** The digits run champagne → bronze
    (`#C3AA87` → `#7C6340`) while the `%` stays flat grey, as in the reference; a
    flat gold number was the most obvious footer difference left. GDI cannot fill
    glyphs with a gradient, so the string is rendered into a 32-bit section as a
    white mask and blended in one pass (measured top row `#BEA888`, bottom
    `#AF9A7C`).
  - **Waiting shows.** After half a second without a new stage the finished part of
    the hairline carries a gold glint that travels along it (two-stop ramps either
    side of the highlight, clipped to the fill, two-second cycle — the peak moved
    74 → 176 px over 1.25 s in the measurement). A finished line never shines.
  The progress line is 3 CSS pixels (the reference's hairline is 2, which read as
  too faint under the enlarged 80 px wordmark), its dot grew to 7 px and is now
  centred on the line instead of offset 1 px up from its top edge — the offset was
  invisible at 2 px and obvious at 3. The light theme's border is the reference's
  `#EAE2D3`.
- Progress is real rather than a sweeping animation: `gui/main.py` reports
  milestones to the splash (`正在初始化组件…`, `正在打开照片库…`, `正在加载照片…`),
  the Win32 card eases the number towards each milestone between stages, and the
  Qt fallback mirrors the same text and percentage.
- The card follows the theme: it reads `ui.theme` from settings (and the Windows
  app theme for `system`) before Qt exists, so a dark-mode user gets the dark
  card. DPI awareness is now detected properly, so the card is drawn crisply
  instead of being stretched by Windows.
- The card declares an arrow cursor and answers `WM_SETCURSOR` with it, so it
  never asks for a busy pointer of its own. Measured caveat: on this machine the
  pointer over the card still shows Windows' "application is starting" cursor
  (arrow + hourglass) for the whole splash; it cleared 5.1 s in, exactly when the
  main window was revealed, and stays unchanged under every lever the process has
  (`SetCursor`, `SetForegroundWindow`, a click-through card, `WM_SETCURSOR`
  returning TRUE, an offscreen regular window, pumping the main thread's queue).
  The busy cursor is therefore the OS' own start-up indicator, and the only way to
  clear it earlier is to show the main window earlier.
- The gold fill of the wordmark follows the progress again. Moving the repaint to
  the footer alone left the wordmark frozen after the first frame, because its fill
  depends on the percentage but it sits above the footer. A progress step now also
  invalidates the thin strip the fill is about to advance over, so the filled
  letters keep growing (measured 217 / 785 / 1490 / 2077 gold pixels at 10 / 30 /
  55 / 80 %) while a stage change, which can touch any text, still redraws the
  whole card. Verified again that the window matches the composed frame exactly:
  the only differing pixels are the four rounded corners, which the window region
  clips by design.
- The card no longer blinks when the progress moves. Three things caused it: the
  window let Windows erase its background with the class brush before every
  paint, so the card was briefly replaced by a flat colour; every frame was drawn
  straight onto the window, so the blitted background was visible for the
  milliseconds the text runs took; and every update repainted the whole 960x570
  surface for a 2 px bar step. Now `WM_ERASEBKGND` is answered "already painted",
  each frame is composed in an offscreen buffer and handed over with one BitBlt,
  and only the footer rectangle (progress line, dot, percentage) is invalidated
  and copied. Verified: a byte comparison of the window against the composed frame
  differs only in the four rounded corners (window-region clipping), and sampling
  the card at ~1000 frames/s during movement shows no frame with the wrong
  colours.
- The progress bar advances in steps, the way the reference card does: each
  milestone moves the bar by a damped share of what is left (24 %, at least
  0.4 %) on every second 33 ms tick. An earlier attempt made it time-based and
  perfectly continuous, but the reference look is the stepped one, so it was
  reverted while keeping the fix below (the bar no longer jumps because a frame
  was dropped - it steps on purpose, always by the same amount).
- The card is static apart from the progress line, the percentage and the gold
  fill of the wordmark. The 700 ms entrance that slid the content up 14 px and
  faded it in was removed: those first frames drew the text at a different
  offset than its final position, which read as a double image (`重影`), and it
  made two launches look different depending on how quickly the first paint
  arrived. The ambient glow behind the wordmark stays.
- The Win32 card can no longer fail to appear because of an untyped handle.
  `GradientFill`, `AlphaBlend` and the other GDI/User32 calls that take handles
  now declare their argument types: ctypes marshals an untagged `HDC` as a 32-bit
  int, so a handle above 2G raised `OverflowError` inside the splash thread on
  some launches and the card silently fell back to the Qt one. Cost stays out of
  the way: the gradient/glow/border are rendered once into a memory DC and every
  frame is a BitBlt plus a few text runs, fonts are cached instead of recreated
  per line, and the card stops repainting once progress settles.
- The Win32 card draws the same card as the Qt one. Five separate bugs had made
  it a different design: the back buffer was deselected at the end of
  `_build_background`, so `BitBlt` copied a 1x1 placeholder and the window showed
  only its flat background brush (no gradient, no glow); the gradient used the
  horizontal fill mode; the class brush received an RGB value where a `COLORREF`
  is expected (red and blue swapped); the glow painted 26 *opaque* ellipses, so
  the outermost one covered the gradient with a flat disc — it is now a radial
  alpha ramp through `AlphaBlend`; and the label/wordmark/status metrics were
  hand-guessed, so the wordmark was a third too wide and everything sat a few
  pixels off. The metrics now follow the Qt card (7 pt labels, 46 pt wordmark,
  34 px baseline, 22 px status row, 3 px track), and a capture of both renderers
  agrees to within 1-3 px per element.
- The card is now visually the same as the Qt one, not just laid out the same.
  The glow ramp is computed in device pixels (the square texture was stretched to
  the ellipse, which made the falloff 1.6x too steep vertically and left the card
  3 levels too bright at the top edge), the wordmark uses the real
  `Segoe UI Light` family at 46 pt instead of a synthetic light weight that
  rendered 1.6x darker, and text is drawn with greyscale antialiasing.
  Measured against the reference screenshot: background at the top edge
  (246,245,245) on both, wordmark 243 px wide / 246k ink against 238 px / 250k,
  every label within 1-2 px.
- Also fixed while comparing the two renderers: the solid fills inherited the
  stock black pen, so `RoundRect`/`Ellipse` outlined the progress line and the
  gold dot in black; the wordmark's measuring pass deleted a *cached* font, which
  left a dangling handle and made the wordmark draw nothing; and the gold-fill
  clip was restored by selecting a region that was then deleted, which left the
  DC clipped to nothing and silently dropped the whole footer.

- The main window is no longer shown before it is ready. It used to appear the
  moment `MainWindow` was constructed, while the start-up stages were still
  binding the library and loading the sidebar — an album-less window whose
  thread was busy in the scan, which Windows reported with the hourglass
  cursor, until the albums finally appeared seconds later (measured: 25.0 s from
  window creation to "startup complete" on a cold library). The native splash
  now stays up until those stages have built the sidebar, and the window is
  revealed with its content already in place. A 30 s watchdog and the
  `StartupSequence` error hook reveal it anyway if a stage fails.
- The start-up stages stopped pumping the Qt event queue while the splash is
  up. `processEvents()` ran whatever the scan worker had queued, and that
  handler merges rows, writes SQLite and rebuilds the album tree on the UI
  thread; the nested work made the "open library" stage take 23.6 s (now 4.0 s).
  With the in-window overlay (no native splash) the pumping still happens, so
  that path keeps repainting.

- The first feedback window no longer waits for Qt. The Win32 splash (pure
  `ctypes`) was created *after* `import PySide6`, `QApplication` and the
  single-instance guard, so on a cold boot the desktop stayed empty for seconds
  even though the splash was designed to cover exactly that window. It is now
  shown before `PySide6` is imported (a second launch shows it briefly and closes
  it once the single-instance guard confirms the running copy; the guard itself
  needs Qt).
- Package `__init__` modules became lazy (PEP 562). `iPhoto.gui` eagerly imported
  `AppFacade`, and `AppFacade` → services → `MainWindow` → every widget, so even
  `import iPhoto.gui.single_instance` loaded the whole UI. That import dropped
  from 2.48 s to 0.17 s; `iPhoto.gui.main` from 2.34 s to 0.21 s.
- Removed `scipy` and `numba` from the startup path. `reverse_geocoder` (scipy)
  is imported on the first coordinate lookup, and the numba-backed filter
  functions are imported on the first thumbnail/preview render. `numba` alone was
  ~0.5 s warm and several seconds cold, before the splash could appear.
- Warm measurement on the development machine: time from process start to the
  in-window progress overlay fell from 3.26 s to 2.62 s; the splash now appears
  after the Python start instead of after Qt. Cold-boot time is still dominated
  by Windows Defender scanning Qt/numpy DLLs, but that work now happens behind
  the splash.

### Timeline rail

- The rail is now adaptive instead of year-only. A whole library still uses year
  labels; a year-sized view uses months; an ordinary one-month album uses day
  labels. Previously an album whose photos all fell in one year got no rail at
  all (`set_spans` hid it below two years), so only the library root had a
  timeline and albums showed just the floating date pill.
- Month and day spans reuse the existing cached aggregate; day buckets are one
  extra `GROUP BY substr(dt, 1, 10)` and are only requested when the view is
  narrower than three months, so wide views pay nothing.
- Dense ladders skip labels that would overlap (ticks stay), and the active span
  follows the top visible row at the rail's current unit.

### Index scanning

- Incremental scans now compare the file’s `mtime_ns` (new column) instead of
  the capture timestamp in `ts`. Videos exported from a phone keep the original
  creation date while their copy mtime differs, so 3,670 files in a 13,826-file
  library were treated as changed on every launch and re-probed with ffprobe —
  about eight minutes of CPU/IO per start. Legacy rows are accepted on a size
  match and backfilled with their mtime, so the first scan after upgrading does
  not re-extract everything.

### Long-press preview

- **Preview videos now play on the GPU surface, like the detail player.** The
  long-press popup presented every frame through Qt's raster
  `QGraphicsVideoItem`, which converts and paints each decoded frame on the GUI
  thread. Measured on a 4K clip: the raster surface presented at ~15 fps with
  stalls up to 142 ms, while the GPU surface (`VideoArea` →
  `VideoRendererWidget`, the same renderer the detail view uses) delivered the
  clip's full 30 fps. That is why double-click playback was smooth and long-press
  playback periodically hitched, and why the hitch grew with resolution rather
  than with clip length. `PREVIEW_WINDOW_USE_GPU_SURFACE` (default on) routes video
  previews through `_RhiPreviewPopup`; set it to false to fall back to the old
  surface. Verified on the 4K clip: `_using_rhi_popup=True`, 29 fps delivered, the
  raster popup stays hidden.
- **The long-press popup no longer blurs every video frame.** Why double-click
  playback felt smoother than a long press: the detail view plays through
  `VideoArea` (a `QRhiWidget`, GPU), while the long-press popup plays through
  `QGraphicsVideoItem` inside a translucent window — and that window put a
  `QGraphicsDropShadowEffect(blurRadius=48)` on the widget *containing the video*.
  Qt renders an effect's whole subtree into an offscreen image and blurs it on the
  CPU on every repaint, so each decoded frame went through a 48 px blur. Measured
  on a 560x500 popup playing a 720p clip:

  | shadow setup | CPU (one core = 100 %) | frame gap p95 / max |
  |---|---|---|
  | effect on the video frame (before) | **48.9 %** | 36.1 / 40.3 ms |
  | effect moved to a static sibling | 41.6 % | 36.3 / 60.7 ms |
  | **pre-rendered shadow pixmap (now)** | **17.2 %** | 36.2 / 41.3 ms |

  A sibling backplate did not help because the video repaints inside the same
  window, so the effect was still recomputed. The shadow is now a pixmap of
  stacked rounded rects, rendered once per popup size and drawn by the window
  behind the frame: a blit instead of a blur. The RHI popup keeps its effect —
  its video lives on a separate GPU surface that never repaints its window.
  Measured shadow falloff is unchanged: alpha 176 at the frame edge, 57 at 6 px,
  2 at the window edge.
- **Long-press is smooth again.** It regressed when the 180° orientation fix
  (`ac532ab`) put a synchronous `probe_video_rotation()` back into
  `show_preview()` — the exact pattern that was removed in June because a cold
  `ffprobe` blocked the GUI thread. The warm-up added later only covered the case
  where the probe won a 130 ms race. Measured on this machine, long press on a
  720p clip:

  | | before | after |
  |---|---|---|
  | rotation verdict, GUI thread | 0.5 ms warm / **87.3 ms** when the probe executor was busy | **0.7 ms**, always |
  | `MediaController.load()`, 36 MB clip | **22.4 ms** (14 ms read + 8 ms copy) | **0.2 ms** |
  | `show_preview()` | 4–6 ms | 3–10 ms |

  Three changes:
  - The routing decision never probes: `cached_video_rotation()` answers from a
    mirror of the probe cache, and a miss means "open the light surface now, ask
    later". The size probe that runs anyway carries the verdict, so a genuine 180°
    clip (3 of 2,300 in the library that motivated the original fix) switches
    surfaces right after it completes.
  - The probe executor went from one worker to three, so a warm-up no longer
    queues behind the popup's size probe. A warm-up is recorded as warm only after
    it succeeds (it used to be marked before it started, so a queued or failed
    probe was treated as warm and the next press probed on the GUI thread).
  - The media memory cache shrank from 128 MB to 8 MB. The read happens
    synchronously when a clip opens, so every long press on an ordinary phone clip
    paid for reading and copying the whole file to make Live Photo looping
    seamless. Live companions are a few megabytes; longer clips now stream from
    disk, and looping falls back to `stop()`+`play()` exactly as >128 MB clips
    already did.
- A visible long-press preview now registers foreground viewing, so face and OCR
  scans pause while the popup plays instead of competing with it.
- The container-rotation probe is warmed from a background thread on mouse
  press.

### Background AI scans

- Face and OCR inference are bounded to 2 intra-op threads (1 inter-op,
  `IPHOTO_FACE_THREADS` overrides). InsightFace and RapidOCR both defaulted to
  one thread per core, so a single automatic scan saturated the machine.
- The face scan’s ONNX sessions now actually receive those bounds. InsightFace’s
  `model_zoo.get_model()` drops `sess_options` when it builds each
  `ModelRouter`, so the limit only reached OpenCV/BLAS and every inference still
  opened one thread per core. The router is wrapped instead: one inference on a
  24-core machine went from 23.8 CPU-seconds / 14 cores to 2.8 / 1.9 cores (and
  finished slightly faster).
- Both scans step aside while the user is viewing media: photo detail, grid
  scrolling and video playback register "foreground viewing" and pause them.
- The background-task popup now mirrors the real worker lifecycle: a scan is
  `waiting` until its worker gets the AI gate and reports progress, switches to
  `running` on that first tick (including the model-loading phase), and is
  removed on cancellation instead of lingering as an unfinished row.
- Sequential root scans (the primary library followed by each extra root) now
  share one face/OCR queue and start the workers once, after the final root.
  Previously the next root replaced the workers, discarded the first root's
  queued rows and left both task rows stuck on "等待中".
- Face-scan failures are logged per asset with their reason instead of a single
  "N assets could not be processed" line.
- The face worker now reads the canonical `extension/models/` root instead of
  the legacy `src/extension/models/`. The settings page could report a model as
  installed while `FaceAnalysis` looked in the old tree and tried to download a
  duplicate; the worker now also says “loading” rather than “downloading” when
  the pack in its actual model directory is complete.
- The Windows build script and packaging docs now take face packs from
  `extension/models/` and bundle each extracted `buffalo_*` directory, never the
  legacy `src/extension/models/` tree or its `.zip` archives. A release built
  after the stale tree was removed used to fail its existence check outright;
  before that it could ship an archive InsightFace never reads.
- Face-download progress is translated and no longer claims a fixed 120 MB: the
  English UI used to show the hard-coded Chinese string, and the real download
  depends on the selected pack (`buffalo_l` is ~275 MB, `buffalo_s` ~122 MB).
- Opening 设置 no longer imports ONNX Runtime/torch or opens the index/OCR/people
  databases on the GUI thread. Model, device, search-index and face/OCR coverage
  values load in background probes and show a spinner until they arrive, so the
  window is usable immediately even while an AI scan holds the databases.
- The loading indicator now matches Weflow's settings UI: a 14 px `Loader2`-style
  270° arc in the muted text colour, spinning once per second, with “加载中…” as
  a tooltip rather than visible text. Settings navigation, checkboxes, dropdowns,
  action rows and the OCR photo list use the pointing-hand cursor with the
  existing hover state.
- The settings window now follows the reference overlay more closely: a dimmed
  backdrop over the main window (click it to dismiss), a 48 px drop shadow, a
  1000×760 card that always shrinks to stay smaller than the main window,
  180 ms fade/slide open and 160 ms fade/close, a floating close button without
  a title row, iconised navigation with an animated accent bar, a centred 680 px
  content column, 6 px scrollbars, iOS-style switches on every boolean row and
  focus rings on switches/dropdowns. The shadow belongs to a static sibling of the
  card, so the live status rows and spinners never re-blur the whole panel.
- 设置 → 智能 now has a **查看 OCR 结果** page: a back arrow returns to settings,
  the left column lists recognized photos with thumbnails, and the right pane
  shows every text line found in the selected photo.
- OCR text now participates in the normal search box for Chinese substrings.
  FTS5's `unicode61` tokenizer stores a Chinese run as one token, so searching
  `牛杂` could not find a photo whose OCR text was `莉莉牛杂`; the repository now
  retries the query and falls back to a bounded `LIKE` scan, with the same
  behavior for English substrings and punctuation-safe queries.

### Search index

- The incremental indexer no longer freezes the UI at “正在建立搜索索引” / “0%
  (0/160)”. `EmbeddingIndexWorker` started `EmbeddingWorker` and returned, so
  `QThreadPool` deleted it and PySide6 dropped the progress connections it owned:
  the vectors were written (the log showed “160 processed, 0 failed” in six
  seconds) while the task pill and the settings page never saw a single tick. The
  worker now reports through `IndexRunRelay`, a coordinator-owned `QObject` whose
  queued signals outlive the runnable and land on the GUI thread.
- The interactive first-search panel had the same defect twice: its progress
  callbacks belonged to the deleted runnable, and `QTimer.singleShot` called from
  a pool thread never fires because that thread has no event loop. Both paths now
  share the relay.
- Vectors were stored under `clip-vit-base-patch32` regardless of the active
  model: `EmbeddingWorker` was constructed without `model_name`, so its default
  became both the “already indexed?” query and the storage key. With SigLIP
  selected, the incremental run re-embedded the right photos into the wrong
  model's rows and search could not see them. The active `dir_name` now reaches
  the worker on both paths.
- Model-download messages and the “download finished → build index” hand-off no
  longer rely on a `QTimer` or on running index setup in the download thread; both
  are queued to the GUI thread through coordinator signals.

### Localisation

- The People page is fully translated. Its title, section headings, empty and
  scanning states, refresh button, card menus (rename, new group, hide/unhide,
  pin, merge), group menus, merge/hide/dissolve dialogs and the Info panel's face
  menu were hard-coded English even with the UI in Chinese; every string now goes
  through `tr()` and the page re-applies the language on `languageChanged`
  without a reload.
- Card captions repaint on a language switch, so the unnamed-card fallback reads
  “N 张照片” in Chinese instead of “N photos”.
- Unnamed face chips and generated group labels follow the UI language too
  (“未命名”, “群组 1”), and a previously created “Group 2” still bumps the next
  default label to 3.
- The background-task entry in the bottom-right corner now follows a language
  switch while a scan or index build is still running. Task titles used to store
  the string translated when the task started, so switching to English left
  “正在建立搜索索引 / 正在扫描人脸” in the pill and popup until the task ended;
  they now keep an i18n key that is re-resolved at paint time, and the popup rows
  (state, detail, empty text) refresh on `languageChanged`.
- The Info panel's person picker no longer mixes a hard-coded English “Unnamed”
  with a hard-coded Chinese “(N张)” in the same label.

### People

- Dragging a card near the top or bottom of the People page now scrolls the page,
  so a merge target that is outside the viewport can be reached. The board runs a
  16 ms timer (up to 30 px per tick, slower near the edge), keeps the dragged
  card under the cursor while the content moves, and stops at the list ends or
  when the drag finishes. Previously a card could only be merged with the
  clusters already on screen.

### Correctness fixes found by the failing tests

- Rescans of the library root never pruned stale rows: `compute_album_path()`
  returns `None` for both "outside the library" and "the library root", and the
  root took the external-root branch whose absolute-prefix filter cannot match
  relative rows.
- `datetime.timestamp()` raises `OSError: [Errno 22]` on Windows around the epoch,
  which crashed scan batches for 1970-era dates. Added `utils/timeutils.py`.
- `with sqlite3.connect(...)` commits but never closes: four call sites leaked
  handles, kept the index file locked on Windows and broke corrupted-database
  recovery.
- Sub-albums could not be created after the multi-root change (the depth guard
  still compared against level 1) and were not rendered by the sidebar model
  (two levels only). Levels are now library 1 / album 2 / sub-album 3.
- `PhotoMapView.map_widget()` no longer requires a separate `activate_map()`
  call; both go through the same lazy build.

### Workspace cleanliness

- Album manifests now live in the workspace (`<workspace>/<library>/.iPhoto/
  manifest.json`) when `workspace_base` is set, and a legacy in-library manifest
  is migrated once (id preserved). Previously the path was hard-coded to
  `<library>/.iphoto.album.json`, and `ensure_manifest()` also dropped a marker
  file next to the photos.
- The Qt shader cache reads `workspace_base` from settings before
  `RuntimeContext` exists; without that it fell back to `<library>/.iPhoto` and
  recreated a directory inside the photo folder on every start.

### Architecture and tests

- Removed both layer violations: trail dataclasses moved to
  `domain/models/trail.py`, and the AI search worker gets embeddings through
  `bootstrap/embedding_index.py` instead of importing the index store.
- Test suite: 65 failures → **0** (1473 passed, 34 skipped, three consecutive
  identical runs, exit code 0). The intermittent aborts came from leaked
  `QThread`s being collected while running; `tests/conftest.py` now stops them
  politely after each test.
- Platform-specific tests declare their own preconditions (macOS packaging,
  Windows `QWindow` masks) instead of failing on another OS.

---

## 🚧 Unreleased — macOS Rendering, Map Runtime & Location Resilience

🖥️ *A platform-compatibility pass focused on macOS Metal/QRhi previews,
transparent-window map rendering, safer location assignment, and packaged
runtime coverage.*

### Key Updates

#### 🍎 macOS Media Rendering
- Added platform QRhi backend selection via `IPHOTO_RHI_BACKEND`; macOS now
  prefers Metal when Qt exposes it, while Windows and Linux keep the OpenGL path.
- Added a QRhi-backed image/video adjustment renderer with QSB shader assets for
  image preview, crop overlay, LUTs, and adjusted-video frames.
- Routed macOS long-press video previews through the RHI popup path so adjusted,
  rotate-only, and plain previews share the stable GPU surface.
- Improved high-DPI crop and pan math by converting logical viewport
  coordinates through the actual QRhi render-target scale.

#### 🗺️ Maps Runtime & macOS GL Stability
- Added macOS OsmAnd runtime discovery for `dist-macosx` helper/widget builds
  and a `scripts/sync_macos_map_extension.py` workflow that copies resources,
  search data, `.dylib` binaries, dependencies, rpaths, and ad-hoc signatures.
- Switched the macOS legacy GL map to `QOpenGLWindow + createWindowContainer()`
  to avoid transparent `QOpenGLWidget` FBO composition in the frameless main
  window.
- Hardened map surfaces with opaque backing colors, full-update repaint
  behavior, optional `IPHOTO_MAP_GL_DEBUG` diagnostics, and GL marker rendering
  inside supported map passes.
- Extended standalone map preview backend selection with explicit
  `auto/native/python/legacy` modes and runtime diagnostics.

#### 📍 Assign Location Resilience
- Assign Location now persists the selected place to `global_index.db` even when
  ExifTool is missing or the original file metadata write fails.
- Added user-facing warnings for missing ExifTool or failed GPS write-back while
  keeping the local database assignment intact.
- Sanitized metadata updates before JSON storage so non-serializable third-party
  values cannot corrupt asset rows.

#### 📦 Packaging & Tests
- Updated the Windows Nuitka script to bundle QRhi image/overlay/video shader
  assets and the `maps` package alongside the maps extension.
- Added regression coverage for render backend selection, macOS map GL surface
  formats, native map widget event targets, RHI overlay rendering, map runtime
  sources, macOS extension sync, location assignment fallback, preview windows,
  and worker-side image scaling.

---

## 🚀 v6.0.0 — People, Face Clusters, Groups & Linux Maps Runtime

👥 *A major People release with automatic face clustering, persistent People
state, multi-person groups, richer location metadata, and broader Windows/Linux
runtime packaging.*

### Key Updates

#### 👥 People Face Clusters
- Added the optional **People face-scanning pipeline** powered by InsightFace
  and ONNXRuntime through the `ai-demo` extra.
- Detects faces in image assets, writes cropped face thumbnails, builds face
  embeddings, and clusters them into persistent People cards.
- Added background face-scan scheduling alongside the normal asset scan, with
  `pending`, `done`, `skipped`, `retry`, and `failed` status tracking in the
  global asset index.
- Rebuilt the People persistence model around a rebuildable runtime snapshot
  plus stable People state so names, covers, ordering, hidden flags, and group
  decisions survive rescans and reclustering.

#### 👨‍👩‍👧 People Groups & Dashboard Workflow
- Added **People groups** for collecting photos where multiple selected people
  appear together.
- Group cards support shared-photo queries, cover selection, drag ordering,
  pinned state, and safe disbanding without deleting the underlying people or
  photos.
- Added People card actions for naming, merging, hiding/unhiding, cover
  management, and dashboard filtering for hidden people.
- Hardened merge safety so hidden and visible people cannot be merged by
  accident.
- Split the People dashboard into focused board, card, dialog, shared, and
  widget modules for easier testing and future iteration.

#### 🗺️ Location & Info Panel Improvements
- Added an embedded location map to the floating info panel so geotagged assets
  can show map context directly in metadata view.
- Added location assignment plumbing and background tasks for updating selected
  asset coordinates.
- Improved map source handling, OsmAnd search support, and map widget runtime
  behavior.
- Extended Linux maps support with helper-backed OBF rendering and the native
  OsmAnd widget runtime when the required shared libraries are present.

#### 🧩 Albums, Menus & Pinned Items
- Added persistent pinned-item services for albums, people, and groups.
- Expanded sidebar and gallery context-menu plumbing with shared menu styling
  and consistent action handling.
- Improved album dashboard/sidebar behavior, cover actions, rename/delete
  workflows, and album tree model coverage.
- Added project popup guardrails so routine warnings and confirmations use the
  app-themed popup system instead of native `QMessageBox` surfaces.

#### ⚙️ Scanning, Indexing & Packaging
- Improved the scan pipeline with chunked persistence, scan-merge behavior, and
  global repository tests for move/delete and status preservation scenarios.
- Added People cover caching and thumbnail cache services for faster dashboard
  rendering.
- Updated Nuitka and Debian packaging guidance for bundled `insightface`,
  `onnxruntime`, `extension/models`, Linux maps runtime files, and People-page
  release smoke tests.
- Added troubleshooting guidance for packaged face-scan failures, runtime typing
  compatibility issues, model-cache problems, and Linux XCB/GLX map startup.

#### 🧪 Tests & Reliability
- Added focused coverage for People pipeline clustering, People repositories,
  People service behavior, People dashboard widgets, group workflows, hidden
  state, merge guards, and cover persistence.
- Added tests for info panel maps, map extension download tasks, gallery and
  playback coordinators, album sidebar/model behavior, scan/index sync, and
  Linux map source handling.
- Improved packaged-runtime diagnostics so asset-level face failures are logged
  and retried without deadlocking the full People scan.

---

## 🚀 v5.0.0 — Video Editing, Trim System & Platform Stability

🎬 *Full non-destructive video editing, a visual trim timeline, centralized keyboard shortcuts, and a sweeping round of Linux/GL stability fixes.*

### Key Updates

#### ✂️ Video Editing Workflow
- Introduced a **complete non-destructive video editing suite** powered by a smooth OpenGL-accelerated preview pipeline.
- Added a **visual trim timeline** with thumbnail strip, draggable in/out handles, and real-time playhead clamping inside the trim range.
- Trim in/out points are saved to the sidecar file and **persist across app restarts**; the gallery duration badge now reflects the trimmed length.
- **Playback progress bar** is remapped to the active trim range so the scrubber always tracks the visible portion of the clip.
- Fixed stale progress bar after returning from edit mode — duration is force-synced when the video is reloaded.
- Added **video transport keyboard shortcuts** (seek, play/pause, frame-step) inside the video edit panel.
- Simplified the video edit sidebar section layout for a cleaner editing experience.

#### ⌨️ Centralized Keyboard Shortcuts
- Introduced **`AppShortcutManager`** — a single class that owns all application-level keyboard bindings, eliminating duplicated shortcut setup across components.
- **Space bar** play/pause now works reliably in both gallery view and detail view.
- Added full **gallery-mode video shortcuts**: volume up/down, mute toggle (M key), and playback controls.
- Fixed M-key mute shortcut registration; renamed shortcut volume constant for clarity.

#### 🔍 Zoom Handle in Gallery / Detail View
- Added a **resize/zoom handle** in the video header bar so users can adjust the preview size directly from the gallery and detail view without entering edit mode.
- Zoom state is emitted via `zoomChanged` and properly synced when switching renderer surfaces or clearing a frame.

#### 🐧 Linux GL Playback Stability
- Fixed a **critical black-screen bug** in adjusted (edited) video playback on Linux caused by Qt's QRhi context not owning the OpenGL state needed by the custom GL renderer.
- Aligned the Linux QRhi GL viewer with the Qt GL context; used Qt GL functions for VAO creation with an automatic fallback when QRhi rejects VAO binds.
- Hardened GL matrix uniform uploads and stabilized video frame dispatch on the GUI thread to eliminate flicker and rotation artifacts on Linux.
- Snapshots non-packed video frames before uploading to prevent intermittent corruption.
- Fixed Linux edit-preview viewport sizing and queuing of frames to avoid dropped frames during playback.

#### 🖼️ Crop Overlay & Edit Transition Fixes
- Fixed **crop overlay disappearing** when the overlay VAO was unavailable — the renderer now falls back to default vertex-array state so the orange crop frame always renders.
- Cleared stale pre-existing GL errors before binding the overlay VAO; those errors were silently disabling the overlay on Linux.
- Restored correct **crop-frame fade behavior**: the orange border always remains visible; only handles and guides are suppressed in faded state.
- Deferred restoration of the detail chrome and filmstrip until the edit-exit animation fully completes, preventing layout jumps.
- Respected the user's filmstrip visibility preference when leaving edit mode.
- Fixed video canvas proportions after exiting edit mode by using `crop_center_zoom_strength=1.0` in detail/non-edit mode.

#### 🎞️ Video Metadata & Info Panel
- Implemented **multi-level cross-brand lens extraction** for both video and image assets — the info panel now resolves lens model, focal length, and aperture from multiple ExifTool fields across all major camera brands.
- ExifTool is invoked during video playback enrichment to populate lens/focal-length fields that are absent from the media container.
- Fixed normalization of raw `LensInfo` tuples (e.g. `"23 23 2 2"`) into human-readable strings (`"23mm f/2"`).
- Eliminated duplicated focal-length/aperture suffixes when the lens string already contains mm notation.
- Fixed the `ƒ` aperture format in the info panel display.

#### 🐛 Fixes of major bugs
- Fixed video rotation not refreshing immediately when changed in playback mode.
- Fixed `ExternalToolError` not being caught explicitly during playback metadata enrichment, preventing silent failures.
- Fixed `_restore_detail_video_preview` to correctly use `video_requires_adjusted_preview` and pass raw adjustments on the native render path.
- Fixed out-point reset when re-entering edit mode — `PlaybackCoordinator` now guards trim remapping in edit mode.
- Fixed SHA-1 usage in temp file naming replaced with **SHA-256** for stronger stability guarantees.
- Fixed GL `glBindTexture` redundancy before `glGenerateMipmap` calls.
- Used `ctypes c_uint` GL id buffers to avoid numpy dtype warnings on Windows.
- Fixed `QShortcut` parent widget to use the top-level window instead of a nested widget, preventing shortcuts from silently failing.
- Fixed several other minor bugs and improved overall stability.

---

## 🚀 v4.6.0 — Windows Maps Extension & Offline OsmAnd Runtime

🗺️ *A new Windows-only maps extension brings the offline OsmAnd/OBF runtime into iPhotron, with clearer packaging, installer integration, and a documented upstream build workflow.*

### Key Updates

#### 🗺️ Windows Maps Extension
- Added a self-contained **maps extension** rooted at `src/maps/tiles/extension/` for the offline OBF map runtime.
- The bundled extension now carries `World_basemap_2.obf`, OsmAnd resources, and native runtime binaries in one predictable layout.
- Windows builds can use the native OsmAnd widget runtime for a fuller offline map experience while keeping the repository self-contained.

#### ⚙️ Runtime Selection & Fallback Behavior
- Improved map backend startup so iPhotron can prefer the native Windows widget when the runtime is healthy.
- Preserved the Python/helper-backed OBF renderer as a practical fallback path.
- Linux and macOS continue using the existing Python / legacy map path while the native maps extension remains Windows only.

#### 📦 Packaging & Installer Integration
- Aligned local development, Nuitka packaging, and the Windows installer around the same extension directory contract.
- Documented how the extension is synchronized into packaged builds and optional installer assets.
- Made Windows release work more reproducible by standardizing which runtime artifacts ship with the application.

#### 🧰 Upstream Build Workflow
- Split the OsmAnd runtime build pipeline into the dedicated
  [PySide6-OsmAnd-SDK](https://github.com/OliverZhaohaibin/PySide6-OsmAnd-SDK) side project.
- Added clearer developer documentation for building, syncing, and validating the maps extension from the upstream workspace.
- Improved the handoff between runtime experimentation in the side project and release packaging in the main iPhotron repository.

---

## 🚀 v4.5.0 — Color Grading Expansion & Video Compatibility Improvements

🎨 *A richer color grading workflow, new creative tools, stronger video compatibility, and more native desktop window behavior.*

### Key Updates

#### 🎨 Expanded Color Grading Workflow
- Further refined the color grading experience for smoother, more precise adjustment workflows.
- Added new editing tools including **Definition**, **Noise Reduction**, **Sharpen**, and **Vignette**.
- **Sharpen** includes dedicated `Intensity`, `Edges`, and `Falloff` controls, while **Vignette** adds `Strength`, `Radius`, and `Softness` adjustments.
- Improved the overall editing flow to make advanced adjustments feel more consistent and intuitive.

#### 🎬 Video Preview & Playback Fixes
- **Fixed preview black borders:** Videos now render correctly in preview mode without unwanted letterboxing artifacts.
- **Fixed HEVC and HDR display issues:** Improved compatibility for modern video formats to ensure more reliable playback and preview rendering.
- Better overall media presentation consistency across different codecs and dynamic-range formats.

#### 🐧 Linux Video Thumbnail Reliability
- **Fixed incorrect thumbnail orientation on Linux:** Resolved an intermittent issue that could generate video thumbnails with the wrong rotation.
- Improved thumbnail generation stability for rotated and metadata-sensitive video sources on Linux systems.

#### 🪟 Native Window Snapping
- Added support for native window snapping behavior to better match each platform's built-in desktop experience.
- Window management now feels more natural and integrated across supported operating systems.

---

## 🚀 v4.3.0 — Linux Alpha, RAW Support & Crop Refinements

📸 *Linux enters Alpha testing, RAW workflows arrive, and cropping becomes more precise and familiar.*

### Key Updates

#### 🐧 Linux Version Enters Alpha Testing
- The **Linux version is now officially in Alpha testing**, bringing the iPhotron experience to a whole new platform.
- Early Linux builds extend photo management workflows beyond Windows and macOS while broader compatibility work continues.

#### 📷 Native RAW Image Support
- Added support for **RAW format images**.
- You can now seamlessly import, view, and manage uncompressed, high-quality RAW photos directly inside your library.

#### ✂️ Aspect Ratio Constraints for Cropping
- Added aspect ratio constraint options to the crop tool.
- The cropping workflow now feels closer to the native macOS Photos experience, making edits more intuitive, precise, and familiar.

#### 🐛 Fullscreen and General Bug Fixes
- Fixed a bug affecting fullscreen mode to ensure a more seamless and reliable viewing experience.
- Resolved a range of smaller issues under the hood to improve overall stability.

---

## 🚀 v4.1.0 — MVVM Refinement & Major Scrolling Performance Boost

📸 *A more complete MVVM foundation with dramatically smoother scrolling and more stable large-library browsing.*

### Key Updates

#### 🏗️ MVVM Architecture — More Complete, More Stable State-Driven UI
- **Stronger MVVM boundaries:** Clearer responsibilities across View / ViewModel / Model reduce cross-layer coupling and implicit dependencies.
- **Upgraded state management:** Standardized UI State (`Loading / Content / Empty / Error`) helps prevent edge-case rendering divergence.
- **More consistent unidirectional data flow:** The View only subscribes to ViewModel outputs, while all mutations enter through the ViewModel.
- **Better testability:** Critical logic moved into ViewModel plus UseCase/Service layers for finer unit testing and safer regression coverage.
- **Lifecycle & resource governance:** Subscriptions and async tasks are properly scoped and disposed with lifecycle events to reduce leaks and background overhead.

#### ⚡ Scrolling Performance Boost — Dramatically Smoother Browsing
- **Lighter rendering pipeline:** Reduced unnecessary re-renders and layout recalculations for steadier high FPS while scrolling.
- **Enhanced virtualization for lists and grids:** Improved visible-range computation and reuse strategy to lower UI workload on large datasets.
- **Smarter thumbnail loading:** Prefetching and prioritization now focus on on-screen items, with progressive loading and better decode scheduling.
- **Cache improvements:** Multi-level caching (`memory + disk`) with smarter eviction stabilizes hit rate and reduces redundant decoding.
- **Async task coordination:** Better debouncing and coalescing for rapid scroll events helps avoid main-thread contention and request storms.
- **Lower memory churn:** Fewer transient allocations during fast scrolling reduce GC/ARC pressure and micro-stutters.

---

## 🚀 v4.00 — MVVM Architecture & Advanced Editing

📸 *MVVM architecture for smooth performance, color curves support, and cluster-based map browsing.*

### Key Updates

#### 🏗️ MVVM Architecture — Dramatically Improved Performance
- Complete architectural refactoring to **Model-View-ViewModel (MVVM)** design pattern.
- Clear separation between UI presentation, business logic, and data management layers.
- Reactive UI updates — ViewModel efficiently manages state changes and automatically updates the View.
- Significantly lower UI freezing and lag during photo browsing, editing, and library management.
- Improved memory usage and CPU efficiency through proper data binding and lifecycle management.

#### 🎨 Advanced Color Grading Tools

- **White Balance:** Dedicated panel with Neutral Gray / Skin Tone / Temp & Tint modes; eyedropper sampler for automatic reference white point estimation; Warmth slider with gradient track.
- **Color Curves:** RGB Master curve + individual R/G/B channel curves; interactive editor with draggable control points; Bezier interpolation; histogram overlay.
- **Selective Color:** Six hue-range targets (Red/Yellow/Green/Cyan/Blue/Magenta); independent Hue/Saturation/Luminance controls; feathered hue-distance masking.
- **Levels:** 5-handle input-output tone mapping; per-channel control (RGB/R/G/B); histogram backdrop; smooth interpolation.

#### 🗺️ Cluster-Based Map Browsing
- Smart clustering: automatically groups nearby photos based on GPS coordinates.
- Dynamic cluster sizing adapts to zoom level and photo density.
- Efficient rendering of thousands of GPS-tagged photos.

---

## 🚀 v3.00 — Performance Overhaul

⚡ *Migration to SQLite with global database architecture, optimized for TB-level libraries.*

### Key Updates

#### ⚡ Backend Migration to SQLite with Global Database Architecture
- Complete backend rewrite from JSON-based indexing to **SQLite-powered global database**.
- Single database design — all metadata in one high-performance SQLite database at library root.
- Massive scalability for TB-level photo libraries with hundreds of thousands of files.
- Smart indexing on `parent_album_path`, `ts`, `media_type`, and `is_favorite`.

#### 🏗️ Modular Architecture Refactoring
- 1100+ line monolithic index store split into 5 focused modules: `engine.py`, `migrations.py`, `recovery.py`, `queries.py`, `repository.py`.
- 100% backward compatible.

#### 🛡️ Enhanced Robustness & Efficiency
- Reduced RAM and CPU footprint.
- Automatic recovery with graded repair strategies (REINDEX → Salvage → Reset).
- WAL mode for better concurrency and crash recovery.

#### 💾 Unified Global Cache System
- Single global database replaces scattered `.iPhoto/index.jsonl` files.
- Centralized management for easier backup and sync.

---

## 🌓 v2.3.0 — Dark Mode

📸 *Seamlessly switch between Light and Dark themes.*

### Key Updates

#### 🌓 Comprehensive Dark Mode Support
- Three theme options: System Default, Light Mode, Dark Mode.
- Intelligent theme application across the entire UI.
- Edit mode automatically switches to dark theme for optimal color grading.
- Instant theme switching — no restart required.
- Theme-aware components: sidebar, asset grid, detail viewer, info panel, edit panels, context menus.

#### Additional Improvements
- Enhanced edit mode experience with consistent dark theme.
- Refined color palette with improved accessibility contrast ratios.
- Performance optimizations for faster theme switching.
- Native detection of macOS and Windows system theme preferences.

---

## 🐛 v2.1.1 — Bug Fixes and UI Improvements

### Key Updates

#### 🐛 Bug Fixes
- **Fixed thumbnail synchronization:** After editing photos, thumbnails in aggregated albums now sync properly.
- **Fixed gallery grid auto-sizing:** Grid view dynamically responds to window resizing.

#### 🎨 UI Improvements
- Refined album interface to more closely replicate the macOS Photos experience.
- Improved visual consistency, layout spacing, transitions, and animations.

---

## 🚀 v2.00 — Non-Destructive Photo Editing

📸 *Comprehensive non-destructive editing suite with Adjust and Crop modes.*

### Key Updates

#### 🎨 Non-Destructive Photo Editing
- **Adjust Mode:** Light adjustments (Brilliance, Exposure, Highlights, Shadows, Brightness, Contrast, Black Point), Color adjustments (Saturation, Vibrance, Cast), Black & White mode (Intensity, Neutrals, Tone, Grain).
- **Crop Mode:** Perspective correction, Straighten tool (±45°), horizontal flip, interactive crop box with edge snapping.
- All edits stored in `.ipo` sidecar files — originals remain untouched.
- GPU-accelerated preview with real-time OpenGL 3.3 rendering.

#### 💾 Export System
- Export selected photos or all edited photos.
- Configurable export destination (Basic Library or Ask Every Time).

---

## 🚀 v1.00 — First Stable Release

📸 *A modern, folder-native photo manager for Windows and macOS.*

### Key Features
- **🎥 Live Photo Support:** Auto-pairs HEIC/JPG + MOV files by content-ID or timestamp.
- **🗺 Interactive Map View:** GPS metadata visualization on an interactive map.
- **🗂 Folder = Album:** Each folder becomes an album via `.iphoto.album.json`.
- **🧠 Smart Albums:** Library, All Photos, Videos, Favorites, Recently Deleted.
- **🖼 Immersive Detail Viewer:** Filmstrip navigation and floating playback controls.
- **ℹ️ Floating Metadata Panel:** EXIF, camera/lens info, exposure, aperture, file size.
- **⚙️ Rich Interactions:** Drag-and-drop, context menus, incremental scanning, async thumbnail loading.
