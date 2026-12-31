"""
Audio-driven retake cutter, transcript director, and B-roll matcher for Video Studio.

0 AI credits by default (local faster-whisper + smart retake/phrase algorithms):
1. Transcribes the ORIGINAL audio locally with word-level timestamps (via FFmpeg decode).
2. Detects & marks repeated phrases, stumbled retakes, and "video editing instruction" cues
   so the FIRST/aborted take is automatically cut and the CLEAN later take is kept.
3. Remaps word timestamps accurately onto the edited (tightened) timeline.
4. Generates strictly relevant, grammatically natural contiguous on-screen phrases,
   spoken metrics (e.g. "3 Checks"), and animated checklist cards (never jumbled words
   and never unrelated filler text).
5. Uses a strict relevance threshold for B-roll: NEVER inserts an unrelated clip on weak words.
6. Optionally refines retakes & titles via a tiny transcript-only LLM call when
   GEMINI_API_KEY or OPENAI_API_KEY is configured in the environment.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
import urllib.error
import urllib.request
from functools import lru_cache
from pathlib import Path
from typing import Callable

import numpy as np

EDGE_STOPWORDS = {
    "a", "an", "the", "and", "or", "but", "if", "so", "yet", "nor", "for", "of",
    "in", "on", "at", "to", "by", "as", "is", "am", "are", "was", "were", "be",
    "been", "being", "it", "its", "that", "this", "then", "than", "with", "from",
    "into", "about", "just", "also", "very", "really", "you", "your", "i", "my",
    "we", "our", "me", "us", "they", "their", "them", "he", "his", "she", "her",
    "can", "will", "would", "could", "should", "do", "does", "did", "have", "has",
    "had", "any", "some", "how", "what", "which", "who", "when", "where", "why",
    "before", "after", "while", "because", "um", "uh", "hmm", "like", "okay", "ok",
    "well", "yeah", "yes", "now", "here", "there", "own",
    # Hinglish edge fillers
    "toh", "hai", "hain", "aur", "ki", "ka", "ke", "ko", "se", "mein", "par",
    "pe", "bhi", "ek", "ye", "yeh", "woh", "wo", "kya", "nahi", "nhi", "na",
    "jo", "agar", "phir", "fir", "ab", "abhi", "matlab", "dekho", "dosto", "bhai",
}

ALL_FILLERS = EDGE_STOPWORDS | {
    "basically", "actually", "literally", "guys", "welcome", "hello", "hey", "hi",
    "gonna", "wanna", "gotta", "lets", "let", "thing", "things", "stuff",
}

ACRONYMS = {
    "ai": "AI", "api": "API", "apis": "APIs", "aws": "AWS", "ec2": "EC2",
    "vps": "VPS", "cpu": "CPU", "gpu": "GPU", "ram": "RAM", "ssd": "SSD",
    "sql": "SQL", "llm": "LLM", "llms": "LLMs", "ui": "UI", "ux": "UX",
    "cli": "CLI", "sdk": "SDK", "url": "URL", "dns": "DNS", "ssl": "SSL",
    "tls": "TLS", "http": "HTTP", "https": "HTTPS", "ssh": "SSH", "ftp": "FTP",
    "cdn": "CDN", "pdf": "PDF", "csv": "CSV", "json": "JSON", "xml": "XML",
    "html": "HTML", "css": "CSS", "js": "JS", "ts": "TS", "php": "PHP",
    "mp4": "MP4", "mov": "MOV", "mkv": "MKV", "fps": "FPS", "hd": "HD",
    "4k": "4K", "sfx": "SFX", "pip": "PiP", "lufs": "LUFS", "ide": "IDE",
    "gpt": "GPT", "rag": "RAG", "mcp": "MCP", "seo": "SEO", "saas": "SaaS",
    "b2b": "B2B", "roi": "ROI", "ipo": "IPO", "mb": "MB", "gb": "GB",
    "tb": "TB", "ms": "ms", "s3": "S3", "ml": "ML", "os": "OS", "pc": "PC",
    "youtube": "YouTube", "github": "GitHub", "openai": "OpenAI",
    "nextjs": "Next.js", "fastapi": "FastAPI", "ffmpeg": "FFmpeg",
    "iphone": "iPhone", "macos": "macOS", "nodejs": "Node.js", "javascript": "JavaScript",
    "typescript": "TypeScript", "wordpress": "WordPress", "chatgpt": "ChatGPT",
    "deepmind": "DeepMind", "anthropic": "Anthropic", "pytorch": "PyTorch",
    "instagram": "Instagram", "tiktok": "TikTok", "linkedin": "LinkedIn",
    "claude": "Claude", "gemini": "Gemini", "python": "Python", "docker": "Docker",
    "linux": "Linux", "ubuntu": "Ubuntu", "react": "React", "redis": "Redis",
}

# Strong topic nouns only (prevents weak words like "case", "try", "small" triggering random B-roll!)
STRONG_BROLL_TOPICS: list[tuple[str, set[str], set[str]]] = [
    # (filename_stem_hint, strong_single_word_triggers, supporting_keywords)
    ("humanoid_ai_robot", {"chatgpt", "openai", "anthropic", "claude", "gemini", "llm", "llms", "robot", "neural", "agent", "agents"}, {"ai", "model", "models", "prompt", "bot", "whisper", "transcript", "automation"}),
    ("datacenter_server_racks_glowing", {"aws", "ec2", "vps", "datacenter", "docker", "kubernetes", "ubuntu", "linux"}, {"server", "servers", "cloud", "host", "hosting", "deploy", "container", "cluster", "infrastructure"}),
    ("server_rack_ethernet_network_cables", {"dns", "ssl", "tls", "ethernet", "https", "proxy", "nginx", "caddy"}, {"network", "bandwidth", "latency", "traffic", "request", "port", "http", "domain", "connection", "upload", "download"}),
    ("glowing_fiber_optic_data_network", {"fiber", "optical", "throughput"}, {"fast", "faster", "speed", "instant", "stream", "streaming", "realtime", "sync", "transfer"}),
    ("cpu_microchip_circuit_board", {"cpu", "gpu", "microchip", "silicon", "nvidia", "processor"}, {"chip", "chips", "hardware", "core", "cores", "thread", "benchmark", "arm"}),
    ("pc_motherboard_ram_slots", {"motherboard", "ram", "ssd", "macbook"}, {"memory", "laptop", "pc", "specs", "disk", "storage", "upgrade"}),
    ("cybersecurity_hacker_hoodie", {"cybersecurity", "hacker", "firewall", "encrypt", "encryption", "breach", "ransomware", "malware"}, {"security", "hack", "password", "auth", "token", "attack", "vulnerability", "private"}),
    ("stock_market_candlestick_trading", {"stock", "stocks", "candlestick", "trading", "valuation", "ipo", "nasdaq", "revenue", "billion", "trillion"}, {"market", "chart", "growth", "profit", "invest", "finance", "analytics"}),
    ("us_hundred_dollar_cash_bills", {"dollar", "dollars", "rupee", "rupees", "cash", "billing", "credits"}, {"money", "cost", "price", "pricing", "cheap", "expensive", "budget", "pay", "paid"}),
    ("software_developer_coding_multi_monitor", {"python", "javascript", "typescript", "react", "nextjs", "fastapi", "vscode", "software", "programming", "frontend", "backend", "api"}, {"developer", "engineer", "coding", "code", "website", "app", "project", "framework"}),
    ("code_typing_on_dark_monitor", {"syntax", "terminal", "github", "git", "regex", "compiler", "refactor", "debugging"}, {"code", "coding", "script", "function", "command", "debug", "bug", "repo", "commit"}),
    ("scrolling_programming_code_data_screen", {"sql", "postgres", "mongodb", "json", "dataset", "algorithm"}, {"data", "database", "log", "logs", "pipeline", "analytics", "csv"}),
    ("stressed_frustrated_developer", {"frustrated", "stressed", "headache", "burnout", "crash", "crashes"}, {"problem", "error", "errors", "fail", "failed", "broken", "stuck", "bug", "mistake"}),
    ("tech_team_collaborating_in_modern", {"startup", "coworkers", "founders", "collaboration"}, {"team", "company", "business", "client", "office", "meeting", "launch"}),
    ("hands_scrolling_typing_on_smartphone", {"iphone", "android", "smartphone", "tiktok", "instagram", "reels"}, {"phone", "mobile", "short", "shorts", "vertical", "swipe", "scroll"}),
    ("high_voltage_electricity_power_grid", {"electricity", "voltage", "megawatt", "gigawatt"}, {"power", "energy", "grid", "overload", "watt"}),
    ("planet_earth_rotating_in_space", {"worldwide", "planet", "orbit", "global"}, {"world", "earth", "everywhere", "online", "internet"}),
]

METRIC_RE = re.compile(
    r"(?<!\w)(\$?\d+(?:[.,]\d+)?\s*(?:%|percent|x|times|k|m|b|mb|gb|tb|kb|ms|sec|secs|second|seconds|min|mins|minute|minutes|hour|hours|hr|hrs|fps|px|lufs|credit|credits|dollar|dollars|rs|inr|rupee|rupees|checks?|steps?|tips?|rules?|ways?|reasons?|mistakes?|points?|tools?|ideas?|cases?)?)(?!\w)",
    re.IGNORECASE,
)

NUMBER_WORDS = {
    "zero": "0", "one": "1", "two": "2", "three": "3", "four": "4", "five": "5",
    "ten": "10", "twenty": "20", "thirty": "30", "fifty": "50", "hundred": "100",
}


@lru_cache(maxsize=2)
def _get_whisper_model(model_name: str):
    from faster_whisper import WhisperModel
    try:
        return WhisperModel(model_name, device="cpu", compute_type="int8", local_files_only=True)
    except Exception:
        return WhisperModel(model_name, device="cpu", compute_type="int8")


def _decode_audio_16k_mono(media_path: Path) -> np.ndarray:
    """Decode any video/audio file to 16kHz mono float32 via ffmpeg (bypasses PyAV quirks)."""
    res = subprocess.run(
        [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-i", str(media_path),
            "-vn", "-ac", "1", "-ar", "16000",
            "-f", "f32le", "pipe:1",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if res.returncode != 0 or not res.stdout:
        raise RuntimeError(f"FFmpeg audio decode failed: {res.stderr.decode('utf-8', errors='ignore')[:400]}")
    return np.frombuffer(res.stdout, dtype=np.float32).copy()


def transcribe_audio_local(
    media_path: Path,
    model_name: str | None = None,
    on_status: Callable[[str], None] | None = None,
) -> dict:
    """Transcribe audio locally on CPU with faster-whisper (0 AI credits)."""
    chosen = (model_name or os.environ.get("WHISPER_MODEL", "base")).strip() or "base"
    if on_status:
        on_status(f"Transcribing audio locally ({chosen}, 0 credits)")

    audio_np = _decode_audio_16k_mono(media_path)
    model = _get_whisper_model(chosen)
    segments_iter, info = model.transcribe(
        audio_np,
        beam_size=1,
        vad_filter=True,
        vad_parameters={"min_silence_duration_ms": 300},
        word_timestamps=True,
        condition_on_previous_text=False,
    )

    segments: list[dict] = []
    texts: list[str] = []
    for seg in segments_iter:
        txt = (seg.text or "").strip()
        if not txt:
            continue
        words = []
        if seg.words:
            for w in seg.words:
                wt = (w.word or "").strip()
                if wt:
                    words.append({
                        "word": wt,
                        "start": round(float(w.start), 3),
                        "end": round(float(w.end), 3),
                    })
        segments.append({
            "start": round(float(seg.start), 3),
            "end": round(float(seg.end), 3),
            "text": txt,
            "words": words,
        })
        texts.append(txt)

    return {
        "model": chosen,
        "language": getattr(info, "language", "en") or "en",
        "segments": segments,
        "full_text": " ".join(texts).strip(),
    }


def _norm_word(raw: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (raw or "").lower())


def flatten_words(transcript: dict) -> list[dict]:
    out: list[dict] = []
    for seg in transcript.get("segments") or []:
        for w in seg.get("words") or []:
            nw = _norm_word(w.get("word", ""))
            if nw:
                out.append({
                    "word": w["word"],
                    "norm": nw,
                    "start": float(w["start"]),
                    "end": float(w["end"]),
                })
    return out


def find_retake_cuts(transcript: dict) -> list[dict]:
    """
    Detect repeated words, repeated n-grams (retakes/stumbles), and spoken
    'video editing instruction' directives using Whisper word timestamps.
    Always cuts the FIRST/aborted attempt and keeps the CLEAN later attempt.
    Returns list of {'start', 'end', 'reason', 'text'}.
    """
    words = flatten_words(transcript)
    if len(words) < 4:
        return []

    cuts: list[dict] = []
    n = len(words)
    skip_until = -1

    # 1. Catch explicit spoken "video editing instruction ..." directive sentences
    for seg in transcript.get("segments") or []:
        low = (seg.get("text") or "").lower()
        if "video editing instruction" in low:
            cuts.append({
                "start": max(0.0, float(seg["start"]) - 0.05),
                "end": float(seg["end"]) + 0.05,
                "reason": "editing instruction",
                "text": seg["text"],
            })

    # 2. Immediate & near-adjacent repeated n-grams (n = 8 down to 2)
    # Example: "compare your output, compare your output with the expected..."
    # Cuts the FIRST "compare your output," cleanly right up to the second start!
    i = 0
    while i < n:
        if i <= skip_until:
            i += 1
            continue
        matched = False
        for k in range(min(8, (n - i) // 2), 1, -1):
            seq1 = [words[i + j]["norm"] for j in range(k)]
            # Skip pure filler loops unless exact 3+ words
            if k == 2 and all(w in EDGE_STOPWORDS for w in seq1):
                continue
            # Look for the repeated phrase starting right after seq1 (gap of 0..3 filler/stumble words)
            for gap in range(0, min(4, n - (i + k) - k + 1)):
                j_start = i + k + gap
                seq2 = [words[j_start + j]["norm"] for j in range(k)]
                if seq1 == seq2:
                    # Only treat as a retake if spoken within ~8s
                    if words[j_start]["start"] - words[i]["start"] <= 8.0:
                        cut_start = max(0.0, words[i]["start"] - 0.02)
                        cut_end = max(cut_start + 0.15, words[j_start]["start"] - 0.06)
                        snippet = " ".join(words[m]["word"] for m in range(i, j_start))
                        cuts.append({
                            "start": round(cut_start, 3),
                            "end": round(cut_end, 3),
                            "reason": "repeated phrase",
                            "text": snippet,
                        })
                        skip_until = j_start - 1
                        i = j_start
                        matched = True
                        break
            if matched:
                break
        if not matched:
            i += 1

    # 3. Single immediate stutter word repeats (e.g. "the the", "and and" or "compare, compare")
    for idx in range(n - 1):
        if words[idx]["norm"] == words[idx + 1]["norm"] and len(words[idx]["norm"]) >= 3:
            if words[idx + 1]["start"] - words[idx]["start"] <= 1.6:
                c_st = max(0.0, words[idx]["start"] - 0.02)
                c_en = max(c_st + 0.10, words[idx + 1]["start"] - 0.02)
                if not any(not (c_en <= c["start"] or c_st >= c["end"]) for c in cuts):
                    cuts.append({
                        "start": round(c_st, 3),
                        "end": round(c_en, 3),
                        "reason": "word repeat",
                        "text": words[idx]["word"],
                    })

    # Merge overlapping cuts
    if not cuts:
        return []
    cuts.sort(key=lambda c: c["start"])
    merged: list[dict] = [cuts[0]]
    for c in cuts[1:]:
        if c["start"] <= merged[-1]["end"] + 0.08:
            merged[-1]["end"] = max(merged[-1]["end"], c["end"])
            merged[-1]["text"] = f"{merged[-1]['text']} {c['text']}".strip()
        else:
            merged.append(c)
    return merged


def subtract_cuts_from_segments(
    keep_segments: list[tuple[float, float]],
    cut_ranges: list[dict],
) -> list[tuple[float, float]]:
    """Subtract retake/repeat ranges from silence-trimmed keep_segments."""
    if not cut_ranges:
        return keep_segments

    result: list[tuple[float, float]] = []
    for st, en in keep_segments:
        pieces = [(st, en)]
        for c in cut_ranges:
            cs, ce = float(c["start"]), float(c["end"])
            next_pieces: list[tuple[float, float]] = []
            for ps, pe in pieces:
                if ce <= ps or cs >= pe:
                    next_pieces.append((ps, pe))
                else:
                    if cs - ps >= 0.18:
                        next_pieces.append((ps, cs))
                    if pe - ce >= 0.18:
                        next_pieces.append((ce, pe))
            pieces = next_pieces
        result.extend((round(a, 3), round(b, 3)) for a, b in pieces if b - a >= 0.18)

    return result or keep_segments


def remap_transcript_to_segments(transcript: dict, keep_segments: list[tuple[float, float]]) -> dict:
    """
    Map original Whisper word timestamps precisely onto the concatenated edited timeline
    so graphics land on the exact spoken millisecond after silence & retake cuts.
    """
    words = flatten_words(transcript)
    if not words:
        return {"language": transcript.get("language", ""), "segments": [], "full_text": ""}

    # Build cumulative timeline offset map
    mapped_segs: list[tuple[float, float, float]] = []  # (orig_start, orig_end, new_start)
    cursor = 0.0
    for st, en in keep_segments:
        mapped_segs.append((st, en, cursor))
        cursor += (en - st)

    new_words: list[dict] = []
    for w in words:
        mid = (w["start"] + w["end"]) * 0.5
        for os_, oe_, ns_ in mapped_segs:
            if os_ <= mid <= oe_:
                ws = ns_ + max(0.0, w["start"] - os_)
                we = ns_ + min(oe_ - os_, w["end"] - os_)
                new_words.append({
                    "word": w["word"],
                    "start": round(ws, 3),
                    "end": round(max(ws + 0.05, we), 3),
                })
                break

    if not new_words:
        return {"language": transcript.get("language", ""), "segments": [], "full_text": ""}

    # Group into natural punctuation/pause clauses
    phrases: list[dict] = []
    buf: list[dict] = []
    for idx, w in enumerate(new_words):
        buf.append(w)
        wt = w["word"]
        gap_next = (new_words[idx + 1]["start"] - w["end"]) if idx + 1 < len(new_words) else 9.0
        ends_strong = any(wt.endswith(p) for p in (".", "?", "!"))
        ends_clause = any(wt.endswith(p) for p in (",", ";", ":")) and len(buf) >= 2
        if ends_strong or ends_clause or gap_next >= 0.45 or len(buf) >= 12:
            phrases.append({
                "start": buf[0]["start"],
                "end": buf[-1]["end"],
                "text": " ".join(x["word"] for x in buf).strip(),
                "words": list(buf),
            })
            buf = []
    if buf:
        phrases.append({
            "start": buf[0]["start"],
            "end": buf[-1]["end"],
            "text": " ".join(x["word"] for x in buf).strip(),
            "words": list(buf),
        })

    full_text = " ".join(p["text"] for p in phrases).strip()
    return {
        "language": transcript.get("language", "en"),
        "segments": phrases,
        "full_text": full_text,
    }


def _smart_case_word(raw: str) -> str:
    stripped = raw.strip(".,!?;:\"'()[]{}—–-")
    if not stripped:
        return ""
    low = stripped.lower()
    if low in ACRONYMS:
        return ACRONYMS[low]
    if stripped.isupper() and len(stripped) <= 5:
        return stripped
    return stripped[0].upper() + stripped[1:].lower() if stripped.isalpha() else stripped


def _extract_tokens(text: str) -> list[str]:
    return [t for t in re.findall(r"[A-Za-z0-9$%:+./-]+", text or "") if t]


def extract_metric(text: str) -> str:
    """Extract an exact spoken metric/list-hook like '3 Checks', '10x', '500 MB', '0 Credits'."""
    low_txt = (text or "").lower()
    m_zw = re.search(
        r"\b(zero|one|two|three|four|five|ten|twenty|thirty|fifty|hundred)\s+(percent|credits?|times|seconds?|minutes?|hours?|dollars?|checks?|steps?|tips?|rules?|ways?|reasons?|mistakes?)\b",
        low_txt,
    )
    if m_zw:
        num = NUMBER_WORDS.get(m_zw.group(1), m_zw.group(1))
        unit = m_zw.group(2)
        if unit == "percent":
            return f"{num}%"
        if unit == "times":
            return f"{num}x"
        # Skip plain "one case" / "one way" unless strong number or "checks/steps/tips/rules"
        if num == "1" and unit not in ("credit", "credits", "percent"):
            pass
        else:
            return f"{num} {unit.capitalize()}"

    for match in METRIC_RE.finditer(text or ""):
        raw = match.group(1).strip()
        low = raw.lower()
        has_unit = bool(re.search(r"[\$%a-z]", low))
        if not has_unit:
            try:
                val = float(raw.replace(",", ""))
                if val < 10 or (1990 <= val <= 2035):
                    continue
            except ValueError:
                continue
        norm = re.sub(r"\s*percent\b", "%", raw, flags=re.IGNORECASE)
        norm = re.sub(r"\s*times\b", "x", norm, flags=re.IGNORECASE)
        norm = re.sub(r"\s+", " ", norm).strip()
        if len(norm) <= 14:
            norm = re.sub(
                r"(\d+)\s*(mb|gb|tb|kb|lufs|fps|px|k|m|b)\b",
                lambda m: f"{m.group(1)} {m.group(2).upper()}" if len(m.group(2)) > 1 else f"{m.group(1)}{m.group(2).upper()}",
                norm,
                flags=re.IGNORECASE,
            )
            norm = re.sub(r"(\d+)X\b", r"\1x", norm)
            if re.search(r"\d+\s+[a-z]{3,}$", norm):
                p1, p2 = norm.split(" ", 1)
                norm = f"{p1} {p2.capitalize()}"
            return norm
    return ""


def clean_contiguous_phrase(text: str, max_words: int = 4) -> str:
    """
    Build a grammatically natural, CONTIGUOUS 2-4 word display phrase directly from text.
    Never jumps over middle words to glue unrelated tokens together!
    """
    raw_words = [w.strip(".,!?;:\"'()[]{}—–-") for w in (text or "").split()]
    raw_words = [w for w in raw_words if w]
    if not raw_words:
        return ""

    # Trim leading & trailing edge filler words
    start = 0
    end = len(raw_words)
    while start < end and raw_words[start].lower() in EDGE_STOPWORDS:
        start += 1
    while end > start and raw_words[end - 1].lower() in EDGE_STOPWORDS:
        end -= 1

    trimmed = raw_words[start:end]
    if not trimmed:
        return ""

    # If still long, take the best contiguous window up to max_words
    if len(trimmed) > max_words:
        best_win = trimmed[:max_words]
        best_score = -1
        for i in range(len(trimmed) - max_words + 1):
            win = trimmed[i:i + max_words]
            if win[0].lower() in EDGE_STOPWORDS or win[-1].lower() in EDGE_STOPWORDS:
                continue
            sc = sum(
                (3 if w.lower() in ACRONYMS else 0)
                + (2 if any(ch.isdigit() for ch in w) else 0)
                + (1 if w.lower() not in ALL_FILLERS and len(w) >= 4 else 0)
                for w in win
            )
            if sc > best_score:
                best_score = sc
                best_win = win
        trimmed = best_win

    # Ensure trailing word isn't a dangling preposition/article
    while len(trimmed) > 1 and trimmed[-1].lower() in EDGE_STOPWORDS:
        trimmed.pop()

    cased = [_smart_case_word(w) for w in trimmed if _smart_case_word(w)]
    if not cased:
        return ""
    return " ".join(cased)


def match_broll_strict(styles_dir: Path | None, text: str, explicit_category: str = "auto") -> Path | None:
    """
    Strictly relevant B-roll matcher:
    - When explicit_category == 'auto', requires >= 1 STRONG topic word OR >= 2 supporting hits.
      NEVER drops in an unrelated clip!
    - When user explicitly picks a category (coding/datacenter/hardware/finance), falls back to that category.
    """
    if not styles_dir or explicit_category == "none":
        return None
    broll_dir = styles_dir / "B rolls"
    if not broll_dir.is_dir():
        return None
    clips = sorted(p for p in broll_dir.glob("*.mp4") if not p.name.startswith("._"))
    if not clips:
        return None

    words = {_norm_word(t) for t in _extract_tokens(text)}
    best_score = 0
    best_clip: Path | None = None

    for stem_hint, strong_set, support_set in STRONG_BROLL_TOPICS:
        strong_hits = len(words & strong_set)
        support_hits = len(words & support_set)
        # Strict gate: must have either 1 unmistakable topic noun or 2+ supporting nouns
        if strong_hits == 0 and support_hits < 2:
            continue
        score = strong_hits * 3 + support_hits
        if score > best_score:
            for c in clips:
                if stem_hint in c.name.lower():
                    best_score = score
                    best_clip = c
                    break

    if best_clip is not None:
        return best_clip

    # Only fall back if the user manually picked a specific B-roll category (not 'auto')
    if explicit_category not in ("auto", "none"):
        from motion_graphics import pick_broll_clip
        return pick_broll_clip(styles_dir, explicit_category)
    return None


_PROVIDER_ENV_KEYS: dict[str, str] = {
    "gemini": "GEMINI_API_KEY",
    "claude": "ANTHROPIC_API_KEY",
    "openai": "OPENAI_API_KEY",
    "groq": "GROQ_API_KEY",
    "deepseek": "DEEPSEEK_API_KEY",
    "openrouter": "OPENROUTER_API_KEY",
    "mistral": "MISTRAL_API_KEY",
    "xai": "XAI_API_KEY",
}

SUPPORTED_AI_PROVIDERS = set(_PROVIDER_ENV_KEYS.keys()) | {"ollama", "auto"}

_OPENAI_COMPAT_SPECS: dict[str, dict[str, Any]] = {
    "openai": {
        "url": "https://api.openai.com/v1/chat/completions",
        "model_env": "OPENAI_MODEL",
        "default_model": "gpt-4o-mini",
        "json_mode": True,
    },
    "groq": {
        "url": "https://api.groq.com/openai/v1/chat/completions",
        "model_env": "GROQ_MODEL",
        "default_model": "llama-3.3-70b-versatile",
        "json_mode": True,
    },
    "deepseek": {
        "url": "https://api.deepseek.com/chat/completions",
        "model_env": "DEEPSEEK_MODEL",
        "default_model": "deepseek-chat",
        "json_mode": True,
    },
    "openrouter": {
        "url": "https://openrouter.ai/api/v1/chat/completions",
        "model_env": "OPENROUTER_MODEL",
        "default_model": "anthropic/claude-haiku-4.5",
        "json_mode": False,
        "headers": {"HTTP-Referer": "https://video.careerflowcv.com", "X-Title": "Video Studio"},
    },
    "mistral": {
        "url": "https://api.mistral.ai/v1/chat/completions",
        "model_env": "MISTRAL_MODEL",
        "default_model": "mistral-small-latest",
        "json_mode": True,
    },
    "xai": {
        "url": "https://api.x.ai/v1/chat/completions",
        "model_env": "XAI_MODEL",
        "default_model": "grok-3-mini",
        "json_mode": True,
    },
}


def _resolve_ai_credentials(ai_provider: str = "off", ai_api_key: str = "") -> tuple[str, str]:
    """Return (provider, api_key) if configured either by UI session header, server .env, or local Ollama."""
    prov = (ai_provider or "off").strip().lower()
    if prov == "anthropic":
        prov = "claude"
    if prov == "off":
        return ("", "")
    key = (ai_api_key or "").strip()
    if prov == "ollama":
        return ("ollama", "local")
    if prov == "auto":
        for cand, env_name in _PROVIDER_ENV_KEYS.items():
            val = os.environ.get(env_name, "").strip()
            if val:
                return (cand, val)
        try:
            from ai_providers.ollama import ollama_status
            if ollama_status(timeout=0.6).get("available"):
                return ("ollama", "local")
        except Exception:
            pass
        return ("", "")
    if prov in _PROVIDER_ENV_KEYS:
        return (prov, key or os.environ.get(_PROVIDER_ENV_KEYS[prov], "").strip())
    return ("", "")


def available_server_ai_providers() -> dict[str, bool]:
    ol_ok = False
    try:
        from ai_providers.ollama import ollama_status
        ol_ok = bool(ollama_status(timeout=0.5).get("available"))
    except Exception:
        ol_ok = False
    out = {prov: bool(os.environ.get(env_name, "").strip()) for prov, env_name in _PROVIDER_ENV_KEYS.items()}
    out["ollama"] = ol_ok
    return out


def _sanitize_error(msg: str, api_key: str) -> str:
    clean = (msg or "").replace(api_key, "***") if api_key else (msg or "")
    clean = re.sub(r"key=[A-Za-z0-9_-]+", "key=***", clean)
    return " ".join(clean.split())[:220]


# Lightweight in-memory circuit breaker so retired (404) or overloaded (503/timeout)
# Gemini models are skipped instead of repeatedly slowing down jobs.
_GEMINI_MODEL_COOLDOWN: dict[str, float] = {}


def _model_in_cooldown(model: str) -> bool:
    until = _GEMINI_MODEL_COOLDOWN.get(model, 0.0)
    return until > time.monotonic()


def _cooldown_model(model: str, seconds: float) -> None:
    _GEMINI_MODEL_COOLDOWN[model] = time.monotonic() + max(5.0, seconds)


def _pick_gemini_models(api_key: str) -> list[str]:
    """Return ordered active Gemini Flash candidates (skipping retired models & active cooldowns)."""
    env_model = os.environ.get("GEMINI_MODEL", "").strip()
    retired = {
        "gemini-2.0-flash",
        "gemini-2.0-flash-lite",
        "gemini-2.5-flash",
        "gemini-2.5-flash-lite",
        "gemini-1.5-flash",
    }
    candidates: list[str] = []
    if env_model:
        candidates.append(env_model)
    for m in (
        "gemini-3.5-flash-lite",
        "gemini-3.8-flash",
        "gemini-flash-lite-latest",
        "gemini-flash-latest",
    ):
        if m not in candidates and not _model_in_cooldown(m):
            candidates.append(m)

    # Also discover active Flash / Flash-Lite models from the key's catalog (handles future renames cleanly)
    if len(candidates) < 4:
        try:
            req = urllib.request.Request(
                "https://generativelanguage.googleapis.com/v1beta/models",
                headers={"x-goog-api-key": api_key},
            )
            with urllib.request.urlopen(req, timeout=8) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            for item in data.get("models") or []:
                methods = item.get("supportedGenerationMethods") or []
                name = (item.get("name") or "").replace("models/", "")
                if (
                    "generateContent" in methods
                    and "flash" in name.lower()
                    and "tts" not in name.lower()
                    and "image" not in name.lower()
                    and name not in retired
                    and not _model_in_cooldown(name)
                    and name not in candidates
                ):
                    candidates.append(name)
        except Exception:
            pass
    # Keep total attempts bounded so a Google outage never eats your job timeout budget
    return (candidates or [env_model or "gemini-3.5-flash-lite"])[:4]


def _parse_json_lenient(raw_text: str) -> dict:
    """Parse LLM JSON even if wrapped in markdown fences or containing minor trailing commas."""
    txt = (raw_text or "").strip()
    if txt.startswith("```"):
        txt = re.sub(r"^```(?:json)?\s*", "", txt, flags=re.IGNORECASE)
        txt = re.sub(r"\s*```$", "", txt).strip()
    try:
        return json.loads(txt)
    except json.JSONDecodeError:
        pass
    s_idx = txt.find("{")
    e_idx = txt.rfind("}")
    if s_idx != -1 and e_idx > s_idx:
        candidate = txt[s_idx : e_idx + 1]
        candidate = re.sub(r",\s*([}\]])", r"\1", candidate)
        return json.loads(candidate)
    return json.loads(txt)


def _call_llm_json(prompt: str, provider: str, api_key: str) -> tuple[dict | None, int, str, str]:
    """
    Make a single low-token transcript-only JSON call to Gemini Flash or GPT-4o-mini.
    Returns (parsed_json, total_tokens, model_name, error_msg). Never logs api_key.
    """
    if not provider or not api_key:
        return (None, 0, "", "No API key provided")

    if provider == "gemini":
        models = _pick_gemini_models(api_key)
        last_err = ""
        for model in models:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
            body = json.dumps({
                "contents": [{"parts": [{"text": prompt}]}],
                "generationConfig": {"responseMimeType": "application/json", "temperature": 0.2},
            }).encode("utf-8")
            req = urllib.request.Request(
                url,
                data=body,
                headers={"Content-Type": "application/json", "x-goog-api-key": api_key},
            )
            try:
                with urllib.request.urlopen(req, timeout=35) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                raw = data["candidates"][0]["content"]["parts"][0]["text"]
                usage = data.get("usageMetadata") or {}
                tokens = int(usage.get("totalTokenCount") or 0)
                return (_parse_json_lenient(raw), tokens, model, "")
            except urllib.error.HTTPError as exc:
                detail = ""
                try:
                    err_body = json.loads(exc.read().decode("utf-8", errors="ignore"))
                    detail = (err_body.get("error") or {}).get("message") or ""
                except Exception:
                    detail = exc.reason or ""
                last_err = _sanitize_error(f"HTTP {exc.code}: {detail}", api_key)
                print(f"[audio_director] AI director (gemini/{model}) failed: {last_err}")
                if exc.code in (401, 403):
                    return (None, 0, "", last_err)
                if exc.code == 404:
                    _cooldown_model(model, 86400.0)  # Retired model — skip for 24h
                elif exc.code in (429, 500, 502, 503, 504):
                    _cooldown_model(model, 90.0)  # High-demand spike — skip for 90s
                continue
            except Exception as exc:
                last_err = _sanitize_error(f"{type(exc).__name__}: {exc}", api_key)
                print(f"[audio_director] AI director (gemini/{model}) failed: {last_err}")
                _cooldown_model(model, 90.0)
                continue
        # Automatic cross-provider failover if server has another configured backup key
        for bk_prov in ("claude", "openai", "groq", "deepseek", "openrouter", "mistral", "xai"):
            bk_key = os.environ.get(_PROVIDER_ENV_KEYS[bk_prov], "").strip()
            if bk_key:
                print(f"[audio_director] Gemini unavailable — failing over to {bk_prov} backup key.", flush=True)
                return _call_llm_json(prompt, bk_prov, bk_key)
        return (None, 0, "", last_err or "No working Gemini Flash model found")

    if provider == "claude":
        return _call_claude_json(prompt, api_key)

    if provider in _OPENAI_COMPAT_SPECS:
        return _call_openai_compat_json(prompt, provider, api_key)

    if provider == "ollama":
        from ai_providers.ollama import OllamaProvider
        res = OllamaProvider().generate_json(prompt, timeout=45)
        if res.ok and res.payload:
            return (res.payload, res.total_tokens, res.model, "")
        return (None, res.total_tokens, res.model, res.error or "Ollama request failed")

    return (None, 0, "", f"Unsupported provider: {provider}")


def _call_claude_json(prompt: str, api_key: str) -> tuple[dict | None, int, str, str]:
    """Call Anthropic Claude Messages API (transcript-only strict JSON)."""
    env_model = os.environ.get("CLAUDE_MODEL", "").strip()
    candidates = []
    if env_model:
        candidates.append(env_model)
    for m in ("claude-haiku-4-5", "claude-sonnet-4-5", "claude-3-5-haiku-latest"):
        if m not in candidates and not _model_in_cooldown(f"claude:{m}"):
            candidates.append(m)
    if not candidates:
        candidates = [env_model or "claude-haiku-4-5"]

    last_err = ""
    for model in candidates[:3]:
        body = json.dumps({
            "model": model,
            "max_tokens": 1800,
            "temperature": 0.2,
            "system": "You are a precise JSON video editing director. Respond ONLY with a valid JSON object — no markdown fences, no commentary.",
            "messages": [{"role": "user", "content": prompt}],
        }).encode("utf-8")
        req = urllib.request.Request(
            "https://api.anthropic.com/v1/messages",
            data=body,
            headers={
                "Content-Type": "application/json",
                "x-api-key": api_key,
                "anthropic-version": "2023-06-01",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=35) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            blocks = data.get("content") or []
            raw = "".join(str(b.get("text") or "") for b in blocks if isinstance(b, dict))
            usage = data.get("usage") or {}
            tokens = int(usage.get("input_tokens") or 0) + int(usage.get("output_tokens") or 0)
            return (_parse_json_lenient(raw), tokens, str(data.get("model") or model), "")
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                err_body = json.loads(exc.read().decode("utf-8", errors="ignore"))
                detail = (err_body.get("error") or {}).get("message") or ""
            except Exception:
                detail = exc.reason or ""
            if exc.code == 404:
                _cooldown_model(f"claude:{model}", 86400)
            elif exc.code in (429, 503, 529):
                _cooldown_model(f"claude:{model}", 90)
            last_err = _sanitize_error(f"HTTP {exc.code}: {detail}", api_key)
            print(f"[audio_director] AI director (claude/{model}) failed: {last_err}")
            if exc.code == 401:
                break
        except Exception as exc:
            _cooldown_model(f"claude:{model}", 60)
            last_err = _sanitize_error(f"{type(exc).__name__}: {exc}", api_key)
            print(f"[audio_director] AI director (claude/{model}) failed: {last_err}")
    return (None, 0, "", last_err or "Claude request failed")


def _call_openai_compat_json(prompt: str, provider: str, api_key: str) -> tuple[dict | None, int, str, str]:
    """Shared JSON caller for OpenAI, Groq, DeepSeek, OpenRouter, Mistral, and xAI."""
    spec = _OPENAI_COMPAT_SPECS[provider]
    model = os.environ.get(spec["model_env"], "").strip() or spec["default_model"]
    url = spec["url"]
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {api_key}",
    }
    headers.update(spec.get("headers") or {})

    use_json_modes = [True, False] if spec.get("json_mode") else [False]
    last_err = ""
    for with_rf in use_json_modes:
        payload: dict[str, Any] = {
            "model": model,
            "temperature": 0.2,
            "messages": [
                {"role": "system", "content": "Respond ONLY with a valid JSON object. No markdown fences or prose."},
                {"role": "user", "content": prompt},
            ],
        }
        if with_rf:
            payload["response_format"] = {"type": "json_object"}
        req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=35) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            raw = data["choices"][0]["message"]["content"]
            usage = data.get("usage") or {}
            tokens = int(usage.get("total_tokens") or 0)
            return (_parse_json_lenient(raw), tokens, str(data.get("model") or model), "")
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                err_body = json.loads(exc.read().decode("utf-8", errors="ignore"))
                detail = (err_body.get("error") or {}).get("message") or ""
            except Exception:
                detail = exc.reason or ""
            last_err = _sanitize_error(f"HTTP {exc.code}: {detail}", api_key)
            # If the model rejects response_format=json_object, retry once without it
            if with_rf and exc.code == 400 and "response_format" in detail.lower():
                continue
            print(f"[audio_director] AI director ({provider}/{model}) failed: {last_err}")
            return (None, 0, "", last_err)
        except Exception as exc:
            last_err = _sanitize_error(f"{type(exc).__name__}: {exc}", api_key)
            print(f"[audio_director] AI director ({provider}/{model}) failed: {last_err}")
            return (None, 0, "", last_err)
    return (None, 0, "", last_err or f"{provider} request failed")


def test_ai_connection(ai_provider: str, ai_api_key: str = "") -> dict:
    """Tiny ~10-token ping to verify provider key & discover working model before uploading video."""
    prov, key = _resolve_ai_credentials(ai_provider, ai_api_key)
    if not prov or not key:
        return {"ok": False, "error": "Enter an API key first (or set it in server .env)."}
    data, tokens, model, err = _call_llm_json('Return {"ok":true}', prov, key)
    if data and not err:
        return {"ok": True, "provider": prov, "model": model, "tokens": tokens}
    return {"ok": False, "provider": prov, "error": err or "Request failed"}


def find_retake_cuts_ai(
    transcript: dict,
    ai_provider: str = "off",
    ai_api_key: str = "",
    edit_prompt: str = "",
) -> tuple[list[dict], int, str, str]:
    """Optional semantic retake detection via transcript-only LLM call."""
    prov, key = _resolve_ai_credentials(ai_provider, ai_api_key)
    if not prov or not key:
        return ([], 0, "", "No API key provided")
    segs = transcript.get("segments") or []
    if len(segs) < 2:
        return ([], 0, "", "")

    extra_rule = f"\nUser-specific cut instructions: {edit_prompt.strip()}\n" if (edit_prompt or "").strip() else ""
    lines = [f"[{s['start']:.2f}-{s['end']:.2f}] {s['text']}" for s in segs[:180]]
    prompt = (
        "You are a video editor removing ONLY retakes, repeated sentences, stumbles, and spoken editing instructions.\n"
        "Return strict JSON: {\"cuts\":[{\"start\":float,\"end\":float,\"reason\":\"retake|repeat|instruction\"}]}\n"
        "Rules: Keep the CLEANER/LATER take whenever a line is repeated. NEVER cut unique content or the final ending sentence "
        "(unless the user explicitly instructs removing a specific segment below). "
        "If there are no retakes, return {\"cuts\":[]}.\n"
        f"{extra_rule}"
        "Transcript:\n" + "\n".join(lines)
    )
    data, tokens, model, err = _call_llm_json(prompt, prov, key)
    if not data or not isinstance(data.get("cuts"), list):
        return ([], tokens, model, err)

    valid: list[dict] = []
    for c in data["cuts"]:
        try:
            st = max(0.0, float(c["start"]))
            en = float(c["end"])
            if en > st + 0.25:
                valid.append({
                    "start": round(st, 3),
                    "end": round(en, 3),
                    "reason": str(c.get("reason") or "ai retake"),
                    "text": f"AI {c.get('reason') or 'retake'}",
                })
        except Exception:
            continue
    return (valid, tokens, model, "")


def _try_llm_director(
    transcript: dict,
    duration: float,
    styles_dir: Path | None,
    include_broll: bool,
    ai_provider: str = "off",
    ai_api_key: str = "",
    edit_prompt: str = "",
    style_prompt: str = "",
) -> tuple[dict | None, int, str, str]:
    """
    Transcript-only AI director (~300-1000 tokens, NO video/frames).
    Returns exact, human-quality headlines, metrics, checklists, callouts & matching B-roll.
    """
    prov, key = _resolve_ai_credentials(ai_provider, ai_api_key)
    if not prov or not key:
        return (None, 0, "", "No API key provided")

    lines = [
        f"[{s['start']:.2f}-{s['end']:.2f}] {s['text']}"
        for s in (transcript.get("segments") or [])
    ]
    if not lines:
        return (None, 0, "", "")

    broll_names: list[str] = []
    if include_broll and styles_dir:
        bd = styles_dir / "B rolls"
        if bd.is_dir():
            broll_names = sorted(p.name for p in bd.glob("*.mp4") if not p.name.startswith("._"))

    target_beats = max(3, min(40, int(duration // 4.8)))
    broll_clause = (
        "Available B-roll filenames (ONLY pick one if it genuinely matches the spoken topic, else null):\n"
        + "\n".join(broll_names)
        if broll_names
        else "No B-roll clips available; always set broll to null."
    )

    custom_notes = []
    if (style_prompt or "").strip():
        custom_notes.append(f"Saved style guidelines: {style_prompt.strip()}")
    if (edit_prompt or "").strip():
        custom_notes.append(f"Specific edit instructions for this video: {edit_prompt.strip()}")
    custom_clause = ("\nUSER STYLE & EDIT INSTRUCTIONS (prioritize these!):\n" + "\n".join(custom_notes) + "\n") if custom_notes else ""

    prompt = (
        "You are a sharp YouTube motion-graphics editor (clean Swiss/minimal style). "
        f"Given this timestamped transcript (total {duration:.1f}s), design roughly {target_beats} non-overlapping visual beats "
        "covering the ENTIRE video from ~1.0s to the end.\n"
        f"{custom_clause}"
        "Return ONLY valid JSON:\n"
        '{"beats":[{"start":float,"end":float,"type":"kinetic_title|callout_card|metric_pulse|checklist|lower_third|broll",'
        '"headline":"exact 2-4 clean capitalized words matching what is spoken right then",'
        '"metric":"optional short number e.g. 3 Checks or 70% for metric_pulse",'
        '"items":["optional 2-4 crisp items for checklist"],'
        '"broll":"exact filename from list or null"}]}\n'
        "STRICT RULES:\n"
        "- Every headline/metric/item must reflect EXACTLY what the speaker is saying at that timestamp (never invent unrelated topics or filler).\n"
        "- Keep text ultra concise, properly capitalized, NO '//' separators, NO repeated phrases.\n"
        "- Start after 0.9s (keep opening facecam visible) and end every beat at least 0.6s before the end.\n"
        "- Mix kinetic_title, callout_card, checklist (whenever speaker lists steps/checks/tips), metric_pulse (numbers), lower_third, and strictly relevant broll.\n"
        f"{broll_clause}\n"
        "Transcript:\n" + "\n".join(lines[:180])
    )
    return _call_llm_json(prompt, prov, key)


def _detect_checklist_items(phrases: list[dict]) -> tuple[str, list[str], float, float] | None:
    """
    When a speaker says '3 checks: X, Y, Z' (or '3 steps/tips/rules'),
    return (heading, [item1, item2, item3], start, end) for an animated checklist card!
    """
    for idx, p in enumerate(phrases):
        metric = extract_metric(p["text"])
        m_list = re.match(r"^([2-5])\s+(Checks?|Steps?|Tips?|Rules?|Ways?|Reasons?|Mistakes?|Points?|Tools?|Ideas?)$", metric, re.IGNORECASE)
        if not m_list:
            continue
        target_n = int(m_list.group(1))
        heading = f"{target_n} {m_list.group(2).capitalize()}"
        items: list[str] = []
        end_t = float(p["end"])
        for nxt in phrases[idx + 1:idx + 1 + target_n + 2]:
            # Skip tiny filler clauses or pure "no X" fragments if we already have longer items
            clean_it = clean_contiguous_phrase(nxt["text"], max_words=4)
            if not clean_it or len(clean_it) < 4:
                continue
            if any(clean_it.lower() == existing.lower() for existing in items):
                continue
            items.append(clean_it)
            end_t = max(end_t, float(nxt["end"]))
            if len(items) >= target_n:
                break
        if len(items) >= 2:
            return (heading, items[:target_n], float(p["start"]), end_t)
    return None


def build_audio_synced_plan(
    transcript: dict,
    duration: float,
    *,
    styles_dir: Path | None,
    user_headline: str,
    user_keywords: str,
    broll_category: str,
    include_broll: bool,
    ai_provider: str = "off",
    ai_api_key: str = "",
    edit_prompt: str = "",
    style_prompt: str = "",
) -> tuple[list[dict], list[dict], dict]:
    """
    Build strictly relevant visual beats anchored directly to remapped edited audio timestamps.
    Returns (events, beat_table, ai_meta).
    """
    phrases = transcript.get("segments") or []
    ai_meta = {"used": False, "provider": "local", "model": "", "tokens": 0}
    if not phrases:
        return [], [], ai_meta

    used_texts: set[str] = set()
    events: list[dict] = []
    beat_table: list[dict] = []

    def _key(txt: str) -> str:
        return re.sub(r"[^a-z0-9]+", "", (txt or "").lower())

    def _is_dup(txt: str) -> bool:
        k = _key(txt)
        return not k or k in used_texts

    def _mark(txt: str) -> None:
        k = _key(txt)
        if k:
            used_texts.add(k)

    def _can_place(s: float, e: float, pad: float = 0.40) -> bool:
        # Leave clean breathing room at the very start (facecam first) and very end (no abrupt end!)
        if e - s < 1.8 or s < 0.8 or e > duration - 0.55:
            return False
        for ev in events:
            if not (e + pad <= ev["start"] or s - pad >= ev["end"]):
                return False
        return True

    # Optional transcript-only LLM director (Gemini Flash / GPT-4o-mini) when enabled
    llm_plan, llm_tokens, llm_model, llm_err = _try_llm_director(
        transcript,
        duration,
        styles_dir=styles_dir,
        include_broll=include_broll and broll_category != "none",
        ai_provider=ai_provider,
        ai_api_key=ai_api_key,
        edit_prompt=edit_prompt,
        style_prompt=style_prompt,
    )
    if llm_err and ai_provider != "off":
        ai_meta["error"] = llm_err
    if llm_plan and isinstance(llm_plan.get("beats"), list):
        from ai_providers.orchestrator import validate_ai_beat_payload
        validated_beats = validate_ai_beat_payload(llm_plan, duration_sec=duration)
        low_m = (llm_model or "").lower()
        if ai_provider in _PROVIDER_ENV_KEYS or ai_provider == "ollama":
            used_prov = ai_provider
        elif "claude" in low_m:
            used_prov = "claude"
        elif "gemini" in low_m:
            used_prov = "gemini"
        elif "deepseek" in low_m:
            used_prov = "deepseek"
        elif "mistral" in low_m:
            used_prov = "mistral"
        elif "grok" in low_m:
            used_prov = "xai"
        elif "/" in low_m:
            used_prov = "openrouter"
        elif low_m.startswith(("llama", "qwen", "gemma")):
            used_prov = "groq" if "versatile" in low_m else "ollama"
        else:
            used_prov = "openai"
        ai_meta = {
            "used": True,
            "provider": used_prov,
            "model": llm_model,
            "tokens": llm_tokens,
        }
        pip_side = "right"
        broll_dir = (styles_dir / "B rolls") if styles_dir else None
        max_llm_beats = max(4, min(45, int(duration // 4.5)))
        for b in validated_beats[:max_llm_beats]:
            bs = round(float(b.get("start", 0.0)), 2)
            be = round(min(duration - 0.55, float(b.get("end", bs + 3.0))), 2)
            btype = str(b.get("type") or "lower_third").strip().lower()
            head = (b.get("headline") or "").strip()
            broll_name = (b.get("broll") or "").strip()
            if btype == "broll" and broll_name and broll_dir and (broll_dir / Path(broll_name).name).is_file():
                if _can_place(bs, be, pad=0.5):
                    bp = broll_dir / Path(broll_name).name
                    events.append({
                        "kind": "pip_broll",
                        "start": bs,
                        "end": be,
                        "pip_side": pip_side,
                        "broll_path": str(bp),
                    })
                    pip_side = "left" if pip_side == "right" else "right"
                    beat_table.append({"time": f"{bs:.1f}s – {be:.1f}s", "type": "B-Roll + PiP (AI)", "spoken": head, "visual": bp.stem.replace("_horizontal_16x9", "").replace("_", " ").title()})
                continue

            if not head or _is_dup(head) or not _can_place(bs, be, pad=0.45):
                continue
            if btype == "checklist" and isinstance(b.get("items"), list) and len(b["items"]) >= 2:
                items = [str(x).strip() for x in b["items"][:4] if str(x).strip()]
                events.append({
                    "kind": "pip_graphic",
                    "variant": "checklist_card",
                    "start": bs,
                    "end": be,
                    "headline": head,
                    "items": items,
                    "pip_side": pip_side,
                })
                pip_side = "left" if pip_side == "right" else "right"
                beat_table.append({"time": f"{bs:.1f}s – {be:.1f}s", "type": "Checklist + PiP (AI)", "spoken": head, "visual": " · ".join(items)})
            elif btype == "metric_pulse":
                m_val = str(b.get("metric") or "").strip() or extract_metric(head) or head
                events.append({
                    "kind": "pip_graphic",
                    "variant": "metric_pulse",
                    "start": bs,
                    "end": be,
                    "headline": head if head.lower() != m_val.lower() else "",
                    "metric_text": m_val,
                    "progress_val": 0.80,
                    "pip_side": pip_side,
                })
                pip_side = "left" if pip_side == "right" else "right"
                beat_table.append({"time": f"{bs:.1f}s – {be:.1f}s", "type": "Metric + PiP (AI)", "spoken": head, "visual": f"{m_val} · {head}"})
            elif btype in ("kinetic_title", "callout_card"):
                events.append({
                    "kind": "pip_graphic",
                    "variant": btype,
                    "start": bs,
                    "end": be,
                    "headline": head,
                    "metric_text": "",
                    "progress_val": 0.8,
                    "pip_side": pip_side,
                })
                pip_side = "left" if pip_side == "right" else "right"
                beat_table.append({"time": f"{bs:.1f}s – {be:.1f}s", "type": ("Title + PiP (AI)" if btype == "kinetic_title" else "Card + PiP (AI)"), "spoken": head, "visual": head})
            else:
                events.append({"kind": "lower_third", "start": bs, "end": be, "text": head})
                beat_table.append({"time": f"{bs:.1f}s – {be:.1f}s", "type": "Callout (AI)", "spoken": head, "visual": head})
            _mark(head)
        if events:
            events.sort(key=lambda e: e["start"])
            beat_table.sort(key=lambda b: float(b["time"].split("s")[0]))
            return events, beat_table, ai_meta

    # Respect simple directive phrases in edit_prompt even in 0-credit local mode
    combined_prompt_low = f"{style_prompt or ''} {edit_prompt or ''}".lower()
    if any(k in combined_prompt_low for k in ("no b-roll", "no broll", "graphics only", "without b-roll")):
        include_broll = False

    # ── Zero-credit full-video audio director (graphics & callouts across the ENTIRE video) ──
    pip_side = "right"
    clean_user_title = (user_headline or "").strip()
    user_kws = [k.strip() for k in (user_keywords or "").split(",") if k.strip()]
    used_broll_stems: set[str] = set()
    used_phrase_keys: list[tuple[float, str]] = []
    last_kind = ""
    last_beat_end = 0.0
    graphic_variant_cycle = ["kinetic_title", "callout_card"]
    gv_idx = 0

    def _is_recent_dup(txt: str, at_t: float) -> bool:
        k = _key(txt)
        if not k:
            return True
        if k in used_texts:
            # Allow long videos (>90s) to revisit a key term only if >45s later
            return not any(pk == k and at_t - pt > 45.0 for pt, pk in used_phrase_keys) if duration > 90.0 else True
        return False

    def _record_text(txt: str, at_t: float) -> None:
        k = _key(txt)
        if k:
            used_texts.add(k)
            used_phrase_keys.append((at_t, k))

    # Reserve any explicit checklist moment first (e.g. "3 checks: X, Y, Z")
    checklist = _detect_checklist_items(phrases)
    checklist_window: tuple[float, float] | None = None
    if checklist and duration >= 8.0:
        head, items, cs, ce = checklist
        cs = round(max(1.5, cs + 0.35), 2)
        ce = round(min(duration - 0.85, max(cs + 3.8, min(ce, cs + 6.0))), 2)
        if _can_place(cs, ce, pad=0.0):
            events.append({
                "kind": "pip_graphic",
                "variant": "checklist_card",
                "start": cs,
                "end": ce,
                "headline": clean_user_title or head,
                "items": items,
                "pip_side": pip_side,
            })
            _record_text(head, cs)
            for it in items:
                _record_text(it, cs)
            beat_table.append({
                "time": f"{cs:.1f}s – {ce:.1f}s",
                "type": "Checklist + PiP",
                "spoken": f"{head}: " + ", ".join(items),
                "visual": f"{clean_user_title or head} ({len(items)} items)",
            })
            checklist_window = (cs, ce)
            pip_side = "left" if pip_side == "right" else "right"
            last_kind = "pip_graphic"

    # Place explicit user keywords early if provided
    if user_kws:
        kw_idx = 0
        for p in phrases:
            if kw_idx >= len(user_kws):
                break
            kw = user_kws[kw_idx]
            ls = round(max(0.85, p["start"]), 2)
            le = round(min(duration - 0.6, ls + 2.5), 2)
            if _can_place(ls, le, pad=0.55) and not _is_recent_dup(kw, ls):
                events.append({"kind": "lower_third", "start": ls, "end": le, "text": kw})
                _record_text(kw, ls)
                beat_table.append({"time": f"{ls:.1f}s – {le:.1f}s", "type": "Callout", "spoken": p["text"], "visual": kw})
                kw_idx += 1

    # Walk chronologically through EVERY phrase from start to finish so NO section stays empty!
    # Minimum breathing gap between consecutive visual beats: ~0.9s for crisp pacing without clutter.
    min_gap = 0.75 if duration <= 35.0 else 1.25
    pip_cooldown = 0.0
    full_screen_count = 1 if checklist_window else 0
    if checklist_window:
        pip_cooldown = checklist_window[1] + 2.0

    for p in phrases:
        ps = max(0.85, float(p["start"]))
        pe = float(p["end"])
        if ps > duration - 1.6:
            break
        # Check spacing relative to already-placed events (including checklist/user keywords)
        if any(not (ps >= ev["end"] + min_gap or pe <= ev["start"] - min_gap) for ev in events):
            # If the phrase itself is long and extends past an earlier beat, shift start into open space
            blocking = [ev for ev in events if not (ps >= ev["end"] + min_gap or pe <= ev["start"] - min_gap)]
            if blocking:
                candidate_s = round(max(ev["end"] for ev in blocking) + min_gap, 2)
                if candidate_s < pe - 0.6 and candidate_s <= duration - 2.0:
                    ps = candidate_s
                else:
                    continue

        phrase_txt = clean_contiguous_phrase(p["text"], max_words=4)
        short_txt = clean_contiguous_phrase(p["text"], max_words=3)
        metric = extract_metric(p["text"])
        if not phrase_txt and not metric:
            continue

        # 1. Check for strictly relevant B-roll cutaway (never repeats same clip back-to-back, keeps opening facecam visible)
        broll_clip = None
        if include_broll and broll_category != "none" and ps >= max(1.2, pip_cooldown) and duration >= 9.0:
            cand_clip = match_broll_strict(styles_dir, p["text"], explicit_category=broll_category)
            if cand_clip is not None and (cand_clip.stem not in used_broll_stems or len(used_broll_stems) >= 3):
                broll_clip = cand_clip

        if broll_clip is not None:
            bs = round(ps, 2)
            be = round(min(duration - 0.65, max(bs + 2.8, min(pe + 0.4, bs + 4.2))), 2)
            if _can_place(bs, be, pad=min_gap):
                events.append({
                    "kind": "pip_broll",
                    "start": bs,
                    "end": be,
                    "pip_side": pip_side,
                    "broll_path": str(broll_clip),
                })
                used_broll_stems.add(broll_clip.stem)
                beat_table.append({
                    "time": f"{bs:.1f}s – {be:.1f}s",
                    "type": "B-Roll + PiP",
                    "spoken": p["text"],
                    "visual": broll_clip.stem.replace("_horizontal_16x9", "").replace("_", " ").title(),
                })
                pip_side = "left" if pip_side == "right" else "right"
                pip_cooldown = be + 3.2
                last_kind = "pip_broll"
                last_beat_end = be
                full_screen_count += 1
                continue

        # 2. Spoken metric / number -> crisp animated Metric Card + PiP (if cooldown allows) or Callout
        if metric and not _is_recent_dup(metric, ps):
            if ps >= max(1.2, pip_cooldown) and duration >= 6.0:
                ms = round(ps, 2)
                me = round(min(duration - 0.65, max(ms + 2.8, min(pe + 0.5, ms + 4.0))), 2)
                if _can_place(ms, me, pad=min_gap):
                    m_nums = set(re.findall(r"\d+", metric))
                    m_words = {w.lower() for w in metric.split()} | {"percent", "times"}
                    cleaned_sub_words = [
                        w for w in short_txt.split()
                        if w.lower() not in m_words and not any(d in w for d in m_nums)
                    ]
                    while cleaned_sub_words and cleaned_sub_words[-1].lower() in EDGE_STOPWORDS:
                        cleaned_sub_words.pop()
                    sub = " ".join(cleaned_sub_words)
                    if sub.lower() in {"using", "with", "within", "every"}:
                        sub = ""
                    events.append({
                        "kind": "pip_graphic",
                        "variant": "metric_pulse",
                        "start": ms,
                        "end": me,
                        "headline": sub,
                        "metric_text": metric,
                        "progress_val": 0.78,
                        "pip_side": pip_side,
                    })
                    _record_text(metric, ms)
                    if sub:
                        _record_text(sub, ms)
                    beat_table.append({
                        "time": f"{ms:.1f}s – {me:.1f}s",
                        "type": "Metric Card + PiP",
                        "spoken": p["text"],
                        "visual": f"{metric} {sub}".strip(),
                    })
                    pip_side = "left" if pip_side == "right" else "right"
                    pip_cooldown = me + 2.8
                    last_kind = "pip_graphic"
                    last_beat_end = me
                    full_screen_count += 1
                    continue

            ls = round(ps, 2)
            le = round(min(duration - 0.6, max(ls + 2.0, min(pe, ls + 2.8))), 2)
            if _can_place(ls, le, pad=min_gap):
                events.append({"kind": "lower_third", "start": ls, "end": le, "text": metric})
                _record_text(metric, ls)
                beat_table.append({"time": f"{ls:.1f}s – {le:.1f}s", "type": "Metric Callout", "spoken": p["text"], "visual": metric})
                last_kind = "lower_third"
                last_beat_end = le
                continue

        # 3. Alternate full-screen Motion Graphic Card + PiP with floating Lower-Third Callouts
        # Ensures rich, varied visuals across the ENTIRE video length!
        display_title = (clean_user_title if (full_screen_count == 0 and clean_user_title) else short_txt) or phrase_txt
        if not display_title or len(display_title) < 4 or _is_recent_dup(display_title, ps):
            continue

        want_fullscreen = (
            ps >= pip_cooldown
            and (full_screen_count == 0 or last_kind == "lower_third" or (ps - last_beat_end) >= 6.0)
            and duration >= 5.5
        )
        if want_fullscreen:
            variant = graphic_variant_cycle[gv_idx % len(graphic_variant_cycle)]
            gv_idx += 1
            gs = round(ps, 2)
            ge = round(min(duration - 0.65, max(gs + 2.8, min(pe + 0.4, gs + 4.0))), 2)
            if _can_place(gs, ge, pad=min_gap):
                events.append({
                    "kind": "pip_graphic",
                    "variant": variant,
                    "start": gs,
                    "end": ge,
                    "headline": display_title,
                    "metric_text": "",
                    "progress_val": 0.80,
                    "pip_side": pip_side,
                })
                _record_text(display_title, gs)
                beat_table.append({
                    "time": f"{gs:.1f}s – {ge:.1f}s",
                    "type": ("Title Card + PiP" if variant == "kinetic_title" else "Callout Card + PiP"),
                    "spoken": p["text"],
                    "visual": display_title,
                })
                pip_side = "left" if pip_side == "right" else "right"
                pip_cooldown = ge + (2.5 if duration <= 35.0 else 3.5)
                last_kind = "pip_graphic"
                last_beat_end = ge
                full_screen_count += 1
                continue

        # Floating lower-third callout directly synced to spoken phrase
        ls = round(ps, 2)
        le = round(min(duration - 0.6, max(ls + 2.0, min(pe + 0.25, ls + 3.0))), 2)
        if _can_place(ls, le, pad=min_gap):
            events.append({"kind": "lower_third", "start": ls, "end": le, "text": display_title})
            _record_text(display_title, ls)
            beat_table.append({"time": f"{ls:.1f}s – {le:.1f}s", "type": "Audio Callout", "spoken": p["text"], "visual": display_title})
            last_kind = "lower_third"
            last_beat_end = le

    events.sort(key=lambda e: e["start"])
    beat_table.sort(key=lambda b: float(b["time"].split("s")[0]))
    return events, beat_table, ai_meta
