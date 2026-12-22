# Light Theme Video Editing Style Guide (Curated Reference Folder)

> **CRITICAL INSTRUCTION FOR AI VIDEO EDITORS (`video-use`, Claude, Gemini, Codex, Remotion / HyperFrames / FFmpeg Agents):**
>
> 1. **Survival-Based Curation**: The creator (**Code with Harry**) curated this folder by **DELETING** the images and video clips he did **NOT** like. **ONLY the files currently remaining on disk represent his approved visual taste.** Never assume every direction in `_design_recipes.json` survived curation.
> 2. **Strict Anti-Bloat Minimalism**: Follow the **Hard Visual Prohibitions** below on EVERY graphic, card, overlay, and animation you generate.

---

## 1. Hard Visual Rules (Non-Negotiable)

1. **NO Top Pill Badges or Metadata Eyebrows**:
   - **Never** add top pill tags, eyebrow headers, or category badges above headlines (e.g., NO `"MODEL // ..."`, NO `"FRONTIER // ..."`, NO `"OPTIMIZATION"`, NO `"SYS.EXEC"`).
   - Keep **only** the main headline/metric and the single core diagram, chart, or short code focus.
2. **NO HUD Bars, Corner Stamps, or Branding Bars**:
   - **Never** add middle, top, or bottom HUD/branding bars (NO `"CODEWITHHARRY"`, NO `"CHAPTER 04"`, NO `"DWG"` corner stamps, NO `"REC ●"`, NO coordinate readouts).
3. **Avoid `"//"` Separators**:
   - Do **not** use `"//"` as a decorative label separator anywhere on screen. Keep typography pure and uncluttered.
4. **Radical Text Minimalism (`60%–70%` Open Grid Negative Space)**:
   - Minimize text ruthlessly. Screen bloat kills visual impact.
   - Aim for **1 bold metric or 1–3 word headline** + **1 clean visual diagram / chart / 2–3 line code spotlight**, surrounded by generous open light-grid breathing room.

---

## 2. Mandatory Discovery Protocol for AI Video Editors

Before proposing an edit plan or rendering any graphic:

1. **Scan surviving files on disk**:
   ```bash
   find . -maxdepth 2 -type f \( -name "*.png" -o -name "*.jpg" -o -name "*.mp4" \) | sort
   ```
2. **Match the target aspect ratio**:
   - **Vertical (`1080×1920` Shorts / Reels)** → inspect surviving references in `9x16_vertical/` and `*_9x16.mp4` in `motion_examples_mp4/`.
   - **Widescreen (`1920×1080` YouTube Long-Form)** → inspect surviving references in `16x9_widescreen/` and `*_16x9.mp4` in `motion_examples_mp4/`.
3. **Count surviving prefixes to infer taste weights**:
   Every file follows `<direction_id>__<shot_number>_<shot_archetype>_<aspect_ratio>.<ext>`.
   - **0 surviving files** for a prefix = **rejected aesthetic** (never use it).
   - **Most surviving files** = Harry's preferred visual language.
   - Visually inspect (`view_file`) surviving stills and video frames to match their exact negative space (`60%–70%`), restraint, and palette.
4. **Pull exact design tokens from `_design_recipes.json`**:
   Read only the **surviving** `direction_id` / `motion_id` entries in `_design_recipes.json` for exact hex colors, CSS/SVG grid specs, Google Font weights, shadows, and cubic/spring easing curves.

---

## 3. Folder Structure

```text
light theme styles/
├── README_FOR_AI_EDITOR.md    ← Read FIRST: hard anti-bloat rules + discovery protocol
├── _design_recipes.json       ← Exact hex, grid CSS, font & easing tokens per prefix
├── 9x16_vertical/             ← Curated 1080×1920 vertical stills (Reels / Shorts)
├── 16x9_widescreen/           ← Curated 1920×1080 widescreen stills (YouTube)
└── motion_examples_mp4/       ← Curated 60fps MP4 motion & easing references (9:16 & 16:9)
```

---

## 4. Production Execution Rules (`video-use` Compatible)

1. **Subtle Structural Grids**:
   - Keep light-theme grid lines subtle (`4%–8%` ink opacity or pale blueprint hairlines) so the hero number, diagram, or code commands instant focus.
2. **Safe Zones & Subtitles on Light Themes**:
   - Keep `180px–240px` clean vertical margins on `9x16` and `110px–160px` horizontal margins on `16x9`.
   - Standard white-only subtitles disappear on light backgrounds — use dark charcoal text (`#11151C`) in a clean pill or bold text with a high-contrast dark stroke, burned **LAST** in FFmpeg.
3. **Assert Font Loading Before Frame Capture**:
   - Explicitly `await document.fonts.load(...)` and verify `document.fonts.check(...) === true` in HyperFrames / Remotion / Playwright so fonts never silently fall back.
4. **Easing & Sequential Reveal**:
   - **Never use `linear` easing.** Use `easeOutCubic` (`1 - (1 - t)^3`), `easeOutExpo`, or subtle spring physics.
   - Animate cleanly (Grid/Card settle → Hero Metric / Diagram motion → Clean `>= 1.2s` hold) with zero extra badges or HUD clutter.
