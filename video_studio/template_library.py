"""
Reusable JSON-configurable Motion Template Library for Video Studio.

Contains 60 curated, Pydantic-validated templates across 12 categories:
- Kinetic Typography (5)
- Cinematic Titles (5)
- Product Advertisements (5)
- Social Media Reels (5)
- YouTube Intros (5)
- Educational Explainers (5)
- Animated Infographics (5)
- Statistics & Charts (5)
- Lower Thirds (5)
- Callouts (5)
- Image Parallax (5)
- Transitions (5)

Every template emits a validated SceneItem configuration for the existing
scene_schema.py engine — ZERO new code generation required per template!
"""

from __future__ import annotations

import uuid
from typing import Any

from scene_schema import SceneItem

TEMPLATE_CATEGORIES: list[dict[str, str]] = [
    {"id": "kinetic_typography", "label": "Kinetic Typography"},
    {"id": "cinematic_titles", "label": "Cinematic Titles"},
    {"id": "product_ads", "label": "Product Ads"},
    {"id": "social_reels", "label": "Social Reels"},
    {"id": "youtube_intros", "label": "YouTube Intros"},
    {"id": "educational", "label": "Educational Explainers"},
    {"id": "infographics", "label": "Animated Infographics"},
    {"id": "stats_charts", "label": "Statistics & Charts"},
    {"id": "lower_thirds", "label": "Lower Thirds"},
    {"id": "callouts", "label": "Callouts"},
    {"id": "image_parallax", "label": "Image Parallax"},
    {"id": "transitions", "label": "Transitions"},
]


def _tpl(
    tid: str,
    name: str,
    category: str,
    description: str,
    scene: dict[str, Any],
    *,
    aspect_hint: str = "any",
    tags: list[str] | None = None,
) -> dict[str, Any]:
    dur = round(float(scene.get("end", 3.0)) - float(scene.get("start", 0.0)), 2)
    return {
        "id": tid,
        "name": name,
        "category": category,
        "description": description,
        "aspect_hint": aspect_hint,
        "duration_sec": max(0.5, dur),
        "tags": tags or [category],
        "scene": scene,
    }


MOTION_TEMPLATES: list[dict[str, Any]] = [
    # ── 1. Kinetic Typography (5) ────────────────────────────────────────────
    _tpl("kt_swiss_hook", "Swiss Bold Hook", "kinetic_typography", "Ultra-clean opening statement with animated accent underline.", {
        "track_id": "trk_graphics", "type": "kinetic_title", "label": "Swiss Bold Hook",
        "start": 0.0, "end": 3.2, "headline": "Build Faster Without Bloat",
        "animation": {"enter": "slide_up", "exit": "fade", "easing": "ease_out_expo", "enter_duration_sec": 0.35, "exit_duration_sec": 0.25},
        "transform": {"x": 0.5, "y": 0.46, "scale": 1.0, "opacity": 1.0, "z_index": 20},
    }, tags=["hook", "minimal", "swiss"]),
    _tpl("kt_cobalt_punch", "Cobalt Impact Statement", "kinetic_typography", "High-contrast blue typographic beat for key arguments.", {
        "track_id": "trk_graphics", "type": "kinetic_title", "label": "Cobalt Statement",
        "start": 0.0, "end": 2.8, "headline": "Simplicity Scales Better",
        "style": {"bg_color": "#FAFAFA", "color": "#09090B", "accent_color": "#0055FF"},
        "animation": {"enter": "scale_pop", "exit": "fade", "easing": "spring"},
    }, tags=["bold", "statement", "cobalt"]),
    _tpl("kt_warm_editorial", "Editorial Pull Quote", "kinetic_typography", "Warm cream canvas with restrained terracotta accent rule.", {
        "track_id": "trk_graphics", "type": "cinematic_caption", "label": "Editorial Quote",
        "start": 0.0, "end": 4.0, "headline": "Good Editing Removes Noise, Not Voice",
        "style": {"bg_color": "#FBF8F3", "color": "#1C1917", "accent_color": "#D94E28"},
        "animation": {"enter": "fade", "exit": "fade", "easing": "ease_out_cubic"},
    }, tags=["quote", "editorial", "warm"]),
    _tpl("kt_dark_kinetic", "Midnight Contrast Punch", "kinetic_typography", "Dark studio slate typography for dramatic mid-video pivots.", {
        "track_id": "trk_graphics", "type": "kinetic_title", "label": "Midnight Punch",
        "start": 0.0, "end": 2.6, "headline": "Here Is What Changed",
        "style": {"bg_color": "#0F172A", "color": "#F8FAFC", "accent_color": "#38BDF8"},
        "animation": {"enter": "slide_left", "exit": "fade", "easing": "ease_out_expo"},
    }, tags=["dark", "pivot", "contrast"]),
    _tpl("kt_rapid_keyword", "Rapid Keyword Flash", "kinetic_typography", "Tight 1.8s kinetic beat for fast-paced talking-head cuts.", {
        "track_id": "trk_graphics", "type": "kinetic_title", "label": "Keyword Flash",
        "start": 0.0, "end": 1.8, "headline": "Zero Latency",
        "style": {"accent_color": "#E62E2D"},
        "animation": {"enter": "scale_pop", "exit": "none", "easing": "ease_out_expo", "enter_duration_sec": 0.2},
    }, tags=["fast", "keyword", "punch"]),

    # ── 2. Cinematic Titles (5) ──────────────────────────────────────────────
    _tpl("ct_chapter_one", "Widescreen Chapter Card", "cinematic_titles", "Centered film-style chapter marker with crisp rule.", {
        "track_id": "trk_graphics", "type": "cinematic_caption", "label": "Chapter 01",
        "start": 0.0, "end": 3.5, "headline": "Chapter One: The Architecture",
        "style": {"bg_color": "#11151C", "color": "#F8FAFC", "accent_color": "#FF5500"},
        "animation": {"enter": "fade", "exit": "fade", "easing": "ease_in_out_cubic", "enter_duration_sec": 0.55, "exit_duration_sec": 0.45},
    }, aspect_hint="16:9", tags=["chapter", "film", "dark"]),
    _tpl("ct_cold_open", "Documentary Cold Open", "cinematic_titles", "Subdued limestone editorial title plate for story intros.", {
        "track_id": "trk_graphics", "type": "cinematic_caption", "label": "Cold Open",
        "start": 0.0, "end": 4.2, "headline": "Inside A Low-Cost Cloud Studio",
        "style": {"bg_color": "#F2F2EE", "color": "#111111", "accent_color": "#E62E2D"},
        "animation": {"enter": "fade", "exit": "fade", "easing": "ease_out_cubic"},
    }, aspect_hint="16:9", tags=["documentary", "intro"]),
    _tpl("ct_act_break", "Minimal Act Break", "cinematic_titles", "Clean breathing-room title card between major segments.", {
        "track_id": "trk_graphics", "type": "cinematic_caption", "label": "Act Break",
        "start": 0.0, "end": 2.8, "headline": "Part Two: Real Benchmarks",
        "style": {"bg_color": "#09090B", "color": "#FAFAFA", "accent_color": "#0055FF"},
        "animation": {"enter": "slide_up", "exit": "fade", "easing": "ease_out_expo"},
    }, aspect_hint="16:9", tags=["act", "divider", "dark"]),
    _tpl("ct_epilogue", "Closing Reflection Plate", "cinematic_titles", "Calm end-frame statement before credits or subscribe CTA.", {
        "track_id": "trk_graphics", "type": "cinematic_caption", "label": "Epilogue",
        "start": 0.0, "end": 4.0, "headline": "Create Once. Refine Forever.",
        "style": {"bg_color": "#1C1917", "color": "#FBF8F3", "accent_color": "#F59E0B"},
        "animation": {"enter": "fade", "exit": "fade", "easing": "ease_out_cubic"},
    }, aspect_hint="16:9", tags=["outro", "ending", "gold"]),
    _tpl("ct_directors_slate", "Minimalist Slate Card", "cinematic_titles", "Left-accent technical slate card for demos and case studies.", {
        "track_id": "trk_graphics", "type": "callout_card", "label": "Director Slate",
        "start": 0.0, "end": 3.0, "headline": "Production Validation Run",
        "style": {"bg_color": "#0F172A", "color": "#F8FAFC", "accent_color": "#10B981"},
        "animation": {"enter": "slide_left", "exit": "fade", "easing": "ease_out_expo"},
    }, aspect_hint="16:9", tags=["slate", "case-study"]),

    # ── 3. Product Advertisements (5) ────────────────────────────────────────
    _tpl("pa_hero_launch", "Hero Product Launch", "product_ads", "Clean showcase plate with geometric frame and subtext.", {
        "track_id": "trk_graphics", "type": "product_reveal", "label": "Product Launch",
        "start": 0.0, "end": 3.8, "headline": "Video Studio v2", "subtext": "Reusable motion graphics on CPU",
        "style": {"bg_color": "#FFFFFF", "color": "#11151C", "accent_color": "#FF5500"},
    }, tags=["launch", "product", "promo"]),
    _tpl("pa_dark_flagship", "Dark Flagship Reveal", "product_ads", "Premium dark-mode product card with cobalt highlight.", {
        "track_id": "trk_graphics", "type": "product_reveal", "label": "Dark Reveal",
        "start": 0.0, "end": 4.0, "headline": "Pro Workflow Kit", "subtext": "Edit once, export every format",
        "style": {"bg_color": "#1E293B", "color": "#F8FAFC", "accent_color": "#38BDF8"},
    }, tags=["dark", "flagship", "saas"]),
    _tpl("pa_feature_spot", "Feature Spotlight", "product_ads", "Highlight one killer capability cleanly with zero clutter.", {
        "track_id": "trk_graphics", "type": "callout_card", "label": "Feature Spotlight",
        "start": 0.0, "end": 3.2, "headline": "Zero Extra AI Credits On Edits",
        "style": {"bg_color": "#FFFFFF", "color": "#0F172A", "accent_color": "#059669"},
    }, tags=["feature", "benefit"]),
    _tpl("pa_pricing_pop", "Bold Pricing Reveal", "product_ads", "Big metric card announcing price, discount, or free tier.", {
        "track_id": "trk_graphics", "type": "metric_pulse", "label": "Pricing Reveal",
        "start": 0.0, "end": 3.2, "headline": "Local CPU Editing Cost", "metric_text": "$0/mo", "progress_val": 0.96,
        "style": {"bg_color": "#FFFFFF", "color": "#11151C", "accent_color": "#059669"},
    }, tags=["pricing", "offer", "free"]),
    _tpl("pa_cta_reveal", "End-of-Ad CTA Card", "product_ads", "Crisp call-to-action card closing a promo or product reel.", {
        "track_id": "trk_graphics", "type": "product_reveal", "label": "Promo CTA",
        "start": 0.0, "end": 3.0, "headline": "Try It Local Today", "subtext": "Self-hosted with PostgreSQL & FFmpeg",
        "style": {"bg_color": "#FBF8F3", "color": "#1C1917", "accent_color": "#D94E28"},
    }, tags=["cta", "promo", "outro"]),

    # ── 4. Social Media Reels (5) ────────────────────────────────────────────
    _tpl("sr_viral_hook", "Vertical Scroll-Stopper", "social_reels", "Punchy 9:16 opener built for the first 2.5 seconds.", {
        "track_id": "trk_graphics", "type": "kinetic_title", "label": "Reel Hook",
        "start": 0.0, "end": 2.4, "headline": "Stop Paying For Re-Renders",
        "style": {"accent_color": "#FF5500"},
        "animation": {"enter": "scale_pop", "exit": "fade", "easing": "spring"},
    }, aspect_hint="9:16", tags=["reels", "shorts", "hook"]),
    _tpl("sr_save_checklist", "Save-This 3-Step List", "social_reels", "Compact animated checklist designed for high saves on Shorts.", {
        "track_id": "trk_graphics", "type": "checklist_card", "label": "3-Step Reel List",
        "start": 0.0, "end": 4.2, "headline": "3 Fast Fixes",
        "items": ["Cut Dead Silence", "Reuse Cached Scenes", "Export At 1080p"],
    }, aspect_hint="9:16", tags=["checklist", "saves", "reels"]),
    _tpl("sr_retention_stat", "Retention Stat Burst", "social_reels", "Big vertical KPI card holding viewer attention mid-reel.", {
        "track_id": "trk_graphics", "type": "metric_pulse", "label": "Reel Stat",
        "start": 0.0, "end": 2.8, "headline": "Faster Cached Export", "metric_text": "8.4x", "progress_val": 0.88,
        "style": {"accent_color": "#0055FF"},
    }, aspect_hint="9:16", tags=["stat", "retention", "shorts"]),
    _tpl("sr_mini_callout", "Floating Hook Tag", "social_reels", "Minimal bottom-left badge layered directly over facecam.", {
        "track_id": "trk_text", "type": "lower_third", "label": "Hook Callout",
        "start": 0.0, "end": 2.5, "headline": "Watch Till The End",
        "transform": {"x": 0.30, "y": 0.82, "scale": 1.0, "opacity": 1.0, "z_index": 30},
    }, aspect_hint="9:16", tags=["overlay", "badge", "reels"]),
    _tpl("sr_follow_cta", "Follow & Part 2 CTA", "social_reels", "Clean closing plate encouraging saves and follows.", {
        "track_id": "trk_graphics", "type": "callout_card", "label": "Follow CTA",
        "start": 0.0, "end": 2.6, "headline": "Save This For Next Edit",
        "style": {"bg_color": "#FFE600", "color": "#111111", "accent_color": "#111111"},
    }, aspect_hint="9:16", tags=["cta", "brutalist", "reels"]),

    # ── 5. YouTube Intros (5) ────────────────────────────────────────────────
    _tpl("yt_episode_title", "YouTube Episode Opener", "youtube_intros", "Crisp 16:9 episode title card with bold Swiss grid.", {
        "track_id": "trk_graphics", "type": "kinetic_title", "label": "Episode Opener",
        "start": 0.0, "end": 3.4, "headline": "How To Edit With Zero AI Waste",
        "style": {"accent_color": "#FF5500"},
    }, aspect_hint="16:9", tags=["youtube", "opener"]),
    _tpl("yt_agenda_roadmap", "Video Agenda Roadmap", "youtube_intros", "Upfront 4-item checklist setting clear viewer expectations.", {
        "track_id": "trk_graphics", "type": "checklist_card", "label": "Agenda Roadmap",
        "start": 0.0, "end": 4.8, "headline": "In This Video",
        "items": ["Live Architecture", "HyperFrames Test", "50+ Templates", "Real Benchmarks"],
    }, aspect_hint="16:9", tags=["agenda", "roadmap", "youtube"]),
    _tpl("yt_teaser_stat", "Cold-Open Metric Teaser", "youtube_intros", "Show the impressive result number before jumping in.", {
        "track_id": "trk_graphics", "type": "metric_pulse", "label": "Teaser Metric",
        "start": 0.0, "end": 3.0, "headline": "Silence Removed Automatically", "metric_text": "-42%", "progress_val": 0.42,
        "style": {"accent_color": "#059669"},
    }, aspect_hint="16:9", tags=["teaser", "metric"]),
    _tpl("yt_channel_reveal", "Minimal Creator Opener", "youtube_intros", "Clean product-style reveal plate for channel or series branding.", {
        "track_id": "trk_graphics", "type": "product_reveal", "label": "Channel Reveal",
        "start": 0.0, "end": 3.2, "headline": "Engineering Breakdown", "subtext": "Episode 14 · Practical AI Tools",
        "style": {"bg_color": "#FAFAFA", "color": "#09090B", "accent_color": "#0055FF"},
    }, aspect_hint="16:9", tags=["brand", "series", "youtube"]),
    _tpl("yt_quick_bridge", "Intro-to-Demo Bridge", "youtube_intros", "Short clean card moving straight from hook into walkthrough.", {
        "track_id": "trk_graphics", "type": "callout_card", "label": "Demo Bridge",
        "start": 0.0, "end": 2.2, "headline": "Let Us Jump Into The Demo",
        "style": {"accent_color": "#0284C7"},
    }, aspect_hint="16:9", tags=["bridge", "demo"]),

    # ── 6. Educational Explainers (5) ────────────────────────────────────────
    _tpl("ed_concept_card", "Concept Definition Card", "educational", "Clean callout explaining a single technical term clearly.", {
        "track_id": "trk_graphics", "type": "callout_card", "label": "Concept Card",
        "start": 0.0, "end": 3.8, "headline": "Content-Addressed Scene Cache",
        "style": {"bg_color": "#FFFFFF", "color": "#0F172A", "accent_color": "#0284C7"},
    }, tags=["definition", "explainer", "edu"]),
    _tpl("ed_step_framework", "4-Step Framework", "educational", "Numbered sequential reveal ideal for tutorials and SOPs.", {
        "track_id": "trk_graphics", "type": "checklist_card", "label": "4-Step Framework",
        "start": 0.0, "end": 5.0, "headline": "How Caching Works",
        "items": ["Hash Scene JSON", "Check Local Cache", "Render Changed Only", "Concat Segments"],
    }, tags=["steps", "tutorial", "framework"]),
    _tpl("ed_myth_fact", "Key Comparison Takeaway", "educational", "Two-bar contrast helping learners retain the core rule.", {
        "track_id": "trk_graphics", "type": "infographic_bar", "label": "Myth vs Fact",
        "start": 0.0, "end": 4.2, "headline": "Full Render vs Incremental",
        "bars": [{"label": "Full Re-Render", "value": 100}, {"label": "Incremental Cache", "value": 18, "color": "#059669"}],
    }, tags=["comparison", "learning"]),
    _tpl("ed_recap_plate", "Lesson Recap Checklist", "educational", "Reinforce 3 takeaways at the end of a tutorial segment.", {
        "track_id": "trk_graphics", "type": "checklist_card", "label": "Lesson Recap",
        "start": 0.0, "end": 4.5, "headline": "Key Takeaways",
        "items": ["Schema First", "Cache Everything", "Keep AI Optional"],
        "style": {"bg_color": "#FBF8F3", "color": "#1C1917", "accent_color": "#D94E28"},
    }, tags=["recap", "summary"]),
    _tpl("ed_rule_of_thumb", "Rule of Thumb Quote", "educational", "Memorable teaching maxim centered on quiet grid paper.", {
        "track_id": "trk_graphics", "type": "cinematic_caption", "label": "Rule of Thumb",
        "start": 0.0, "end": 3.5, "headline": "Only Re-Render What You Changed",
        "style": {"accent_color": "#059669"},
    }, tags=["maxim", "teaching"]),

    # ── 7. Animated Infographics (5) ─────────────────────────────────────────
    _tpl("ig_funnel", "Conversion Funnel Bars", "infographics", "Multi-stage funnel comparison rendered from JSON values.", {
        "track_id": "trk_graphics", "type": "infographic_bar", "label": "Funnel Chart",
        "start": 0.0, "end": 4.5, "headline": "Viewer Funnel",
        "bars": [{"label": "Impressions", "value": 100}, {"label": "3s Hold", "value": 64}, {"label": "30s Watch", "value": 41}, {"label": "Clicks", "value": 14}],
    }, tags=["funnel", "chart", "growth"]),
    _tpl("ig_growth_ramp", "Quarterly Growth Ramp", "infographics", "Four-quarter progress bars ideal for business updates.", {
        "track_id": "trk_graphics", "type": "infographic_bar", "label": "Growth Ramp",
        "start": 0.0, "end": 4.5, "headline": "Monthly Active Creators",
        "bars": [{"label": "Q1", "value": 120}, {"label": "Q2", "value": 240}, {"label": "Q3", "value": 410}, {"label": "Q4", "value": 690}],
        "style": {"accent_color": "#059669"},
    }, tags=["growth", "quarters"]),
    _tpl("ig_budget_split", "Cost Allocation Split", "infographics", "Visualize infrastructure cost breakdown cleanly.", {
        "track_id": "trk_graphics", "type": "infographic_bar", "label": "Cost Split",
        "start": 0.0, "end": 4.2, "headline": "Monthly Hosting Breakdown",
        "bars": [{"label": "Compute (CPU)", "value": 52}, {"label": "S3 Storage", "value": 24}, {"label": "Postgres", "value": 18}, {"label": "AI Tokens", "value": 6}],
        "style": {"accent_color": "#0055FF"},
    }, tags=["budget", "cost", "infra"]),
    _tpl("ig_bench_ladder", "Engine Speed Ladder", "infographics", "Compare 3 rendering approaches side by side.", {
        "track_id": "trk_graphics", "type": "infographic_bar", "label": "Speed Ladder",
        "start": 0.0, "end": 4.2, "headline": "Relative Render Speed",
        "bars": [{"label": "Cold Pillow", "value": 45}, {"label": "Preview Tier", "value": 82}, {"label": "Cache Hit", "value": 100, "color": "#059669"}],
    }, tags=["benchmark", "speed"]),
    _tpl("ig_before_after", "Before vs After Impact", "infographics", "High-contrast two-bar improvement visual.", {
        "track_id": "trk_graphics", "type": "infographic_bar", "label": "Before vs After",
        "start": 0.0, "end": 3.8, "headline": "Manual vs Automated Edit Time",
        "bars": [{"label": "Manual (min)", "value": 90, "color": "#64748B"}, {"label": "Auto-Edit (min)", "value": 8, "color": "#FF5500"}],
    }, tags=["before-after", "impact"]),

    # ── 8. Statistics & Charts (5) ───────────────────────────────────────────
    _tpl("sc_kpi_spike", "Big KPI Percentage", "stats_charts", "Single dramatic percentage with telemetry progress bar.", {
        "track_id": "trk_graphics", "type": "metric_pulse", "label": "KPI Percentage",
        "start": 0.0, "end": 3.2, "headline": "Time Saved On Re-Exports", "metric_text": "87%", "progress_val": 0.87,
    }, tags=["kpi", "percent"]),
    _tpl("sc_token_meter", "AI Cost Efficiency Meter", "stats_charts", "Showcase low token spend per processed clip.", {
        "track_id": "trk_graphics", "type": "metric_pulse", "label": "Cost Meter",
        "start": 0.0, "end": 3.4, "headline": "Avg Transcript Cost / Video", "metric_text": "$0.001", "progress_val": 0.14,
        "style": {"accent_color": "#059669"},
    }, tags=["cost", "tokens", "ai"]),
    _tpl("sc_revenue_pop", "Revenue Milestone", "stats_charts", "High-trust financial metric card with emerald highlight.", {
        "track_id": "trk_graphics", "type": "metric_pulse", "label": "Revenue Stat",
        "start": 0.0, "end": 3.4, "headline": "Annual Recurring Savings", "metric_text": "$24K", "progress_val": 0.78,
        "style": {"accent_color": "#059669"},
    }, tags=["revenue", "finance"]),
    _tpl("sc_multiplier", "Speed Multiplier Stat", "stats_charts", "Highlight speedup factor cleanly.", {
        "track_id": "trk_graphics", "type": "metric_pulse", "label": "Speed Multiplier",
        "start": 0.0, "end": 3.0, "headline": "Faster Iteration Loop", "metric_text": "10x", "progress_val": 0.90,
        "style": {"accent_color": "#0055FF"},
    }, tags=["speed", "multiplier"]),
    _tpl("sc_score_bar", "Benchmark Score Plate", "stats_charts", "Multi-metric scorecard comparing quality targets.", {
        "track_id": "trk_graphics", "type": "infographic_bar", "label": "Score Plate",
        "start": 0.0, "end": 4.2, "headline": "Production Readiness",
        "bars": [{"label": "Reliability", "value": 95}, {"label": "Cache Hit", "value": 92}, {"label": "A/V Sync", "value": 99, "color": "#059669"}],
    }, tags=["score", "metrics"]),

    # ── 9. Lower Thirds (5) ──────────────────────────────────────────────────
    _tpl("lt_speaker_name", "Speaker Name Tag", "lower_thirds", "Clean bottom-left speaker identifier with accent stripe.", {
        "track_id": "trk_text", "type": "lower_third", "label": "Speaker Intro",
        "start": 0.0, "end": 3.5, "headline": "Nikhil · Founder, Video Studio",
        "transform": {"x": 0.24, "y": 0.85, "scale": 1.0, "opacity": 1.0, "z_index": 30},
    }, tags=["speaker", "name"]),
    _tpl("lt_minimal_topic", "Current Topic Tag", "lower_thirds", "Lightweight label announcing the active chapter.", {
        "track_id": "trk_text", "type": "lower_third", "label": "Topic Tag",
        "start": 0.0, "end": 3.0, "headline": "Scene Caching Deep Dive",
        "style": {"accent_color": "#0055FF"},
        "transform": {"x": 0.24, "y": 0.85, "scale": 1.0, "opacity": 1.0, "z_index": 30},
    }, tags=["topic", "minimal"]),
    _tpl("lt_role_emerald", "Guest Role Badge", "lower_thirds", "Emerald-accented lower third for interviews and podcasts.", {
        "track_id": "trk_text", "type": "lower_third", "label": "Guest Badge",
        "start": 0.0, "end": 3.6, "headline": "Engineering Lead · Cloud Infra",
        "style": {"accent_color": "#059669"},
        "transform": {"x": 0.24, "y": 0.85, "scale": 1.0, "opacity": 1.0, "z_index": 30},
    }, tags=["guest", "interview"]),
    _tpl("lt_dark_ticker", "Dark Studio Ticker", "lower_thirds", "High-contrast dark pill for bright backgrounds.", {
        "track_id": "trk_text", "type": "lower_third", "label": "Dark Ticker",
        "start": 0.0, "end": 3.0, "headline": "Live Benchmark Recording",
        "style": {"bg_color": "#11151C", "color": "#FFFFFF", "accent_color": "#FF5500"},
        "transform": {"x": 0.24, "y": 0.85, "scale": 1.0, "opacity": 1.0, "z_index": 30},
    }, tags=["dark", "live"]),
    _tpl("lt_source_cite", "Source Citation Tag", "lower_thirds", "Subtle citation label for data claims or quotes.", {
        "track_id": "trk_text", "type": "lower_third", "label": "Source Cite",
        "start": 0.0, "end": 3.2, "headline": "Source: Internal 1080p Run",
        "style": {"accent_color": "#64748B"},
        "transform": {"x": 0.24, "y": 0.85, "scale": 0.92, "opacity": 0.95, "z_index": 30},
    }, tags=["source", "citation"]),

    # ── 10. Callouts (5) ─────────────────────────────────────────────────────
    _tpl("co_pro_tip", "Pro Tip Callout", "callouts", "Clean tip card for keyboard shortcuts or best practices.", {
        "track_id": "trk_text", "type": "lower_third", "label": "Pro Tip",
        "start": 0.0, "end": 2.8, "headline": "Tip: Press Cmd+Z To Undo",
        "style": {"accent_color": "#0284C7"},
        "transform": {"x": 0.24, "y": 0.85, "scale": 1.0, "opacity": 1.0, "z_index": 30},
    }, tags=["tip", "hint"]),
    _tpl("co_warning", "Important Caveat Alert", "callouts", "Amber/red warning callout highlighting common pitfalls.", {
        "track_id": "trk_text", "type": "lower_third", "label": "Warning Note",
        "start": 0.0, "end": 3.0, "headline": "Caution: Check FFmpeg GPL Flags",
        "style": {"accent_color": "#E62E2D"},
        "transform": {"x": 0.24, "y": 0.85, "scale": 1.0, "opacity": 1.0, "z_index": 30},
    }, tags=["warning", "alert"]),
    _tpl("co_shortcut", "Key Takeaway Box", "callouts", "Mid-screen card emphasizing one unforgettable line.", {
        "track_id": "trk_graphics", "type": "callout_card", "label": "Key Takeaway",
        "start": 0.0, "end": 3.2, "headline": "Reuse Renders Before Scaling CPUs",
        "style": {"accent_color": "#FF5500"},
    }, tags=["takeaway", "card"]),
    _tpl("co_metric_chip", "Stat Callout Badge", "callouts", "Compact numeric badge overlaid without interrupting flow.", {
        "track_id": "trk_text", "type": "lower_third", "label": "Stat Chip",
        "start": 0.0, "end": 2.6, "headline": "0.0ms Audio/Video Drift",
        "style": {"accent_color": "#059669"},
        "transform": {"x": 0.24, "y": 0.85, "scale": 1.0, "opacity": 1.0, "z_index": 30},
    }, tags=["metric", "chip"]),
    _tpl("co_bookmark", "Bookmark Reminder", "callouts", "Polite minimal nudge encouraging viewers to save.", {
        "track_id": "trk_text", "type": "lower_third", "label": "Bookmark Note",
        "start": 0.0, "end": 2.5, "headline": "Docs Linked Below",
        "style": {"accent_color": "#7C3AED"},
        "transform": {"x": 0.24, "y": 0.85, "scale": 1.0, "opacity": 1.0, "z_index": 30},
    }, tags=["reminder", "bookmark"]),

    # ── 11. Image Parallax (5) ───────────────────────────────────────────────
    _tpl("ip_soft_reveal", "Soft Zoom Reveal", "image_parallax", "Gentle motion frame ready for any local image or product shot.", {
        "track_id": "trk_graphics", "type": "product_reveal", "label": "Zoom Reveal",
        "start": 0.0, "end": 3.8, "headline": "Featured Snapshot", "subtext": "Replace asset_path in inspector",
        "transform": {"x": 0.5, "y": 0.5, "scale": 1.05, "opacity": 1.0, "z_index": 20},
        "animation": {"enter": "scale_pop", "exit": "fade", "easing": "ease_in_out_cubic"},
    }, tags=["parallax", "image", "zoom"]),
    _tpl("ip_gallery_frame", "Gallery Showcase Card", "image_parallax", "Warm museum-style matte frame for screenshots or photos.", {
        "track_id": "trk_graphics", "type": "product_reveal", "label": "Gallery Frame",
        "start": 0.0, "end": 4.0, "headline": "UI Architecture View", "subtext": "Modular multi-track workspace",
        "style": {"bg_color": "#FBF8F3", "color": "#1C1917", "accent_color": "#D94E28"},
        "transform": {"x": 0.5, "y": 0.48, "scale": 1.0, "opacity": 1.0, "z_index": 20},
    }, tags=["gallery", "screenshot"]),
    _tpl("ip_pan_left", "Pan-Left Detail Frame", "image_parallax", "Subtle lateral slide plate showcasing design details.", {
        "track_id": "trk_graphics", "type": "product_reveal", "label": "Pan-Left Shot",
        "start": 0.0, "end": 3.5, "headline": "Precision Controls", "subtext": "Frame-accurate timeline editing",
        "animation": {"enter": "slide_left", "exit": "fade", "easing": "ease_out_expo"},
    }, tags=["pan", "detail"]),
    _tpl("ip_dark_spotlight", "Darkroom Media Frame", "image_parallax", "High-contrast dark stage highlighting light UI screenshots.", {
        "track_id": "trk_graphics", "type": "product_reveal", "label": "Darkroom Frame",
        "start": 0.0, "end": 3.8, "headline": "Analytics Overview", "subtext": "Per-video credits & PostgreSQL sync",
        "style": {"bg_color": "#0F172A", "color": "#F8FAFC", "accent_color": "#38BDF8"},
    }, tags=["dark", "ui", "showcase"]),
    _tpl("ip_blueprint_crop", "Blueprint Asset Plate", "image_parallax", "Clean cobalt blueprint showcase ideal for diagrams.", {
        "track_id": "trk_graphics", "type": "product_reveal", "label": "Blueprint Plate",
        "start": 0.0, "end": 3.6, "headline": "System Diagram", "subtext": "Queue · Workers · Cache · S3",
        "style": {"bg_color": "#FAFAFA", "color": "#09090B", "accent_color": "#0055FF"},
    }, tags=["diagram", "blueprint"]),

    # ── 12. Transitions (5) ──────────────────────────────────────────────────
    _tpl("tr_clean_fade", "Clean Fade Bridge", "transitions", "Brief 1.2s minimal fade-in/out beat between topics.", {
        "track_id": "trk_graphics", "type": "cinematic_caption", "label": "Fade Bridge",
        "start": 0.0, "end": 1.4, "headline": "Next",
        "transition_in": {"kind": "fade", "duration_sec": 0.25},
        "transition_out": {"kind": "fade", "duration_sec": 0.25},
        "animation": {"enter": "fade", "exit": "fade", "easing": "ease_in_out_cubic"},
    }, tags=["transition", "fade"]),
    _tpl("tr_cobalt_wipe", "Cobalt Wipe Stinger", "transitions", "Fast energetic transition plate announcing a section switch.", {
        "track_id": "trk_graphics", "type": "kinetic_title", "label": "Cobalt Wipe",
        "start": 0.0, "end": 1.2, "headline": "02",
        "style": {"bg_color": "#0055FF", "color": "#FFFFFF", "accent_color": "#FFFFFF"},
        "transition_in": {"kind": "wipe_left", "duration_sec": 0.2},
    }, tags=["transition", "wipe", "number"]),
    _tpl("tr_brutalist_slash", "Yellow Zine Cut Card", "transitions", "High-energy 1.0s pattern-interrupt beat.", {
        "track_id": "trk_graphics", "type": "callout_card", "label": "Zine Break",
        "start": 0.0, "end": 1.2, "headline": "Now Watch This",
        "style": {"bg_color": "#FFE600", "color": "#111111", "accent_color": "#111111"},
        "animation": {"enter": "scale_pop", "exit": "none", "easing": "spring"},
    }, tags=["transition", "brutalist", "break"]),
    _tpl("tr_dark_dip", "Darkroom Dip Reset", "transitions", "Calm dark transition resetting pacing after dense demos.", {
        "track_id": "trk_graphics", "type": "cinematic_caption", "label": "Dark Dip",
        "start": 0.0, "end": 1.5, "headline": "Summary",
        "style": {"bg_color": "#11151C", "color": "#F8FAFC", "accent_color": "#FF5500"},
        "animation": {"enter": "fade", "exit": "fade", "easing": "ease_out_cubic"},
    }, tags=["transition", "dark", "reset"]),
    _tpl("tr_emerald_step", "Step Marker Stinger", "transitions", "Crisp emerald beat marking the move to the next step.", {
        "track_id": "trk_graphics", "type": "metric_pulse", "label": "Step Stinger",
        "start": 0.0, "end": 1.6, "headline": "Phase Complete", "metric_text": "100%", "progress_val": 1.0,
        "style": {"accent_color": "#059669"},
    }, tags=["transition", "progress", "step"]),
]


def list_template_categories() -> list[dict[str, str]]:
    return list(TEMPLATE_CATEGORIES)


def list_templates(category: str | None = None, query: str | None = None) -> list[dict[str, Any]]:
    cat = (category or "").strip().lower()
    q = (query or "").strip().lower()
    out = []
    for tpl in MOTION_TEMPLATES:
        if cat and cat != "all" and tpl["category"] != cat:
            continue
        if q:
            hay = f"{tpl['name']} {tpl['description']} {' '.join(tpl.get('tags', []))} {tpl['category']}".lower()
            if q not in hay:
                continue
        out.append(tpl)
    return out


def instantiate_template(
    template_id: str,
    *,
    start_sec: float = 0.0,
    overrides: dict[str, Any] | None = None,
) -> SceneItem:
    """Validate and instantiate a reusable template into a fresh SceneItem with zero AI calls."""
    tpl = next((t for t in MOTION_TEMPLATES if t["id"] == template_id), None)
    if tpl is None:
        raise KeyError(f"Unknown template id: {template_id}")
    raw = dict(tpl["scene"])
    dur = max(0.5, float(raw.get("end", 3.0)) - float(raw.get("start", 0.0)))
    raw["id"] = f"sc_{uuid.uuid4().hex[:8]}"
    raw["start"] = round(max(0.0, float(start_sec)), 3)
    raw["end"] = round(raw["start"] + dur, 3)
    if overrides:
        for k in ("headline", "subtext", "metric_text", "label", "items", "bars", "asset_path", "track_id"):
            if k in overrides and overrides[k] is not None:
                raw[k] = overrides[k]
        if "duration_sec" in overrides:
            raw["end"] = round(raw["start"] + max(0.5, float(overrides["duration_sec"])), 3)
        if isinstance(overrides.get("style"), dict):
            raw["style"] = {**(raw.get("style") or {}), **overrides["style"]}
    return SceneItem.model_validate(raw)
