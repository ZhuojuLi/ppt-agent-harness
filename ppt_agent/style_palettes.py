"""Curated multi-palette designer presets and WCAG contrast math for style packs."""
from __future__ import annotations

import colorsys
import re
import secrets
from typing import Any

HEX = re.compile(r"#[0-9A-Fa-f]{6}")


def _rgb(value) -> Any:
    return tuple(int(value[i:i + 2], 16) / 255 for i in (1, 3, 5))


def _hexrgb(rgb) -> Any:
    return "#" + "".join(f"{round(max(0.0, min(1.0, c)) * 255):02X}" for c in rgb)


def _luminance(value) -> Any:
    lin = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in _rgb(value)]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def contrast(a, b) -> Any:
    la, lb = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def _mix(a, b, share) -> Any:
    return _hexrgb(tuple(x + (y - x) * share for x, y in zip(_rgb(a), _rgb(b))))


def _readable(color, bg, ratio) -> Any:
    """Same hue and saturation, lightness moved away from the background(s) just far enough to reach the contrast
    ratio on each of them (text sits on the page and on cards)."""
    surfaces = [bg] if isinstance(bg, str) else list(bg)
    if all(contrast(color, b) >= ratio for b in surfaces):
        return color
    h, l, s = colorsys.rgb_to_hls(*_rgb(color))
    step = -0.01 if _luminance(surfaces[0]) > 0.2 else 0.01
    while 0 <= l <= 1 and any(contrast(_hexrgb(colorsys.hls_to_rgb(h, l, s)), b) < ratio for b in surfaces):
        l += step
        if step < 0 and 0.1 < h < 0.2:
            h = max(0.115, h - 0.004)     # darkened yellow turns olive; designers darken it toward amber/gold
        elif step > 0 and (h >= 0.90 or h <= 0.03):
            # lightened crimson/rose-red turns Barbie pink (#F37C99) on dark navy; warm it toward coral-amber
            h = (h + 0.008) % 1.0
            if 0.055 <= h < 0.5:
                h = 0.055
    return _hexrgb(colorsys.hls_to_rgb(h, max(0.0, min(1.0, l)), s))


def _chromatic(value) -> bool:
    return colorsys.rgb_to_hls(*_rgb(value))[2] > 0.15


# Every pack ships a curated pool of 6 designer-verified, best-match 2–3 colour Light + Dark palettes
# modeled on Apple Keynote, Stripe, Linear, Vercel, Radix, Tailwind, and BCG/McKinsey systems.
# Light surfaces stay crisp & luminous (bg L >= 0.90, panel = pure #FFFFFF elevated cards — NEVER muddy gray-on-gray!);
# dark surfaces step cleanly (deep velvety alt_bg + elevated alt_panel + high-chroma luminous alt_accent & vivid).
PALETTE_KEYS = ("main", "accent", "vivid", "dark_bg")

CURATED_PALETTES: dict[str, list[dict[str, str]]] = {
    "business-stage": [
        {
            "name": "曜石黑 · 深森绿 · 电光青柠（Hardware Keynote）",
            "bg": "#F5F6F3", "panel": "#FFFFFF", "line": "#DFE3DC",
            "ink": "#111613", "muted": "#4B5550",
            "main": "#14532D", "accent": "#65A30D", "vivid": "#B8E935",
            "alt_bg": "#0F1311", "alt_panel": "#19201C", "alt_line": "#2B3630",
            "alt_ink": "#F6F8F5", "alt_muted": "#A3B0A8", "alt_accent": "#C8F04B",
        },
        {
            "name": "深空午夜 · 钴蓝 · 信号炽橙（Flagship Launch）",
            "bg": "#F7F8FA", "panel": "#FFFFFF", "line": "#E2E6EE",
            "ink": "#0F172A", "muted": "#4B5563",
            "main": "#1E3A8A", "accent": "#EA580C", "vivid": "#FF6B2B",
            "alt_bg": "#0C0E14", "alt_panel": "#161B26", "alt_line": "#283145",
            "alt_ink": "#FAFAFA", "alt_muted": "#9CA3AF", "alt_accent": "#FF7A2F",
        },
        {
            "name": "克莱因蓝 · 暖瓷白 · 信号炽橙（Swiss Poster）",
            "bg": "#F6F6F2", "panel": "#FFFFFF", "line": "#E2E2DA",
            "ink": "#0C152B", "muted": "#4B5568",
            "main": "#002FA7", "accent": "#EA580C", "vivid": "#FF6B2B",
            "alt_bg": "#081436", "alt_panel": "#112254", "alt_line": "#233C82",
            "alt_ink": "#F7F9FF", "alt_muted": "#A5B4DB", "alt_accent": "#FF7A2F",
        },
        {
            "name": "深海石板 · 皇家蓝 · 日耀明金（Solar Keynote）",
            "bg": "#F8F9FA", "panel": "#FFFFFF", "line": "#E2E6EC",
            "ink": "#111622", "muted": "#505868",
            "main": "#1E3A5F", "accent": "#D97706", "vivid": "#F59E0B",
            "alt_bg": "#11141B", "alt_panel": "#1C212C", "alt_line": "#303747",
            "alt_ink": "#FAFAFA", "alt_muted": "#A5ADB8", "alt_accent": "#FFD700",
        },
        {
            "name": "午夜钴蓝 · 电光青 · 信号橙（Apple/Stripe Pro）",
            "bg": "#F6F8FC", "panel": "#FFFFFF", "line": "#E1E7F0",
            "ink": "#0F172A", "muted": "#475569",
            "main": "#0369A1", "accent": "#EA580C", "vivid": "#38BDF8",
            "alt_bg": "#0B1220", "alt_panel": "#152036", "alt_line": "#253657",
            "alt_ink": "#F8FAFC", "alt_muted": "#94A3B8", "alt_accent": "#38BDF8",
        },
        {
            "name": "深海青碧 · 绯红珊瑚 · 荧光青（Awwwards Punch）",
            "bg": "#F6F9F9", "panel": "#FFFFFF", "line": "#DDE8E8",
            "ink": "#0F1B1D", "muted": "#4A5E61",
            "main": "#0F766E", "accent": "#E11D48", "vivid": "#F43F5E",
            "alt_bg": "#0F172A", "alt_panel": "#1B263B", "alt_line": "#2E3F5E",
            "alt_ink": "#F8FAFC", "alt_muted": "#9AAEC9", "alt_accent": "#2DD4BF",
        },
    ],
    "management-report": [
        {
            "name": "高定宣白 · 深林墨绿 · 流金（高定咨询标杆）",
            "bg": "#F8F6F1", "panel": "#FFFFFF", "line": "#E5E0D5",
            "ink": "#16211D", "muted": "#52605A",
            "main": "#1B4332", "accent": "#B45309",
            "alt_bg": "#132A22", "alt_panel": "#1C3C31", "alt_line": "#2E5749",
            "alt_ink": "#F7F8F5", "alt_muted": "#A3B8AF", "alt_accent": "#EAB308",
        },
        {
            "name": "瑞士瓷白 · 皇家藏蓝 · 信号红橙（McKinsey）",
            "bg": "#F8FAFC", "panel": "#FFFFFF", "line": "#E2E8F0",
            "ink": "#0F172A", "muted": "#475569",
            "main": "#0F2744", "accent": "#C2410C",
            "alt_bg": "#0C1B33", "alt_panel": "#152A4A", "alt_line": "#264069",
            "alt_ink": "#F8FAFC", "alt_muted": "#94A3B8", "alt_accent": "#F59E0B",
        },
        {
            "name": "冰川灰白 · 钴蓝 · 翡翠绿（Stripe Executive）",
            "bg": "#F7F9FC", "panel": "#FFFFFF", "line": "#E1E7F0",
            "ink": "#0F172A", "muted": "#475569",
            "main": "#1E3A8A", "accent": "#047857",
            "alt_bg": "#0F172A", "alt_panel": "#1E293B", "alt_line": "#334155",
            "alt_ink": "#F8FAFC", "alt_muted": "#94A3B8", "alt_accent": "#34D399",
        },
        {
            "name": "暖象牙白 · 炭黑石板 · 赤铜橙（Boardroom）",
            "bg": "#F9F8F6", "panel": "#FFFFFF", "line": "#E6E3DD",
            "ink": "#181C22", "muted": "#525866",
            "main": "#273449", "accent": "#B93815",
            "alt_bg": "#141C27", "alt_panel": "#1F2A3A", "alt_line": "#334359",
            "alt_ink": "#F8FAFC", "alt_muted": "#A0AEC0", "alt_accent": "#FB923C",
        },
        {
            "name": "暖纸白 · 克莱因靛蓝 · 琥珀金（Swiss Editorial）",
            "bg": "#F7F7F3", "panel": "#FFFFFF", "line": "#E3E3DB",
            "ink": "#0F172E", "muted": "#4B556B",
            "main": "#002FA7", "accent": "#B45309",
            "alt_bg": "#0B173D", "alt_panel": "#14265C", "alt_line": "#26408C",
            "alt_ink": "#F8FAFF", "alt_muted": "#A4B3DB", "alt_accent": "#FCD34D",
        },
        {
            "name": "清银白 · 深海青碧 · 珊瑚红（Modern Consulting）",
            "bg": "#F6FAFA", "panel": "#FFFFFF", "line": "#DCEAE9",
            "ink": "#0E2022", "muted": "#486063",
            "main": "#0F5257", "accent": "#BE123C",
            "alt_bg": "#0C2629", "alt_panel": "#143A3E", "alt_line": "#235B61",
            "alt_ink": "#F6FAFA", "alt_muted": "#9DB8BB", "alt_accent": "#2DD4BF",
        },
    ],
    "education-training": [
        {
            "name": "典雅梅靛 · 暖金（现代研修）",
            "bg": "#F4F3FA", "panel": "#FFFFFF", "line": "#E2DFF0",
            "ink": "#18132A", "muted": "#554D70",
            "main": "#4C1D95", "accent": "#B45309",
            "alt_bg": "#241046", "alt_panel": "#331861", "alt_line": "#4B2787",
            "alt_ink": "#FAF9FF", "alt_muted": "#BFB6DC", "alt_accent": "#FCD34D",
        },
        {
            "name": "清湖薄荷 · 阳光琥珀",
            "bg": "#F4F9F9", "panel": "#FFFFFF", "line": "#DCEAE9",
            "ink": "#0F2429", "muted": "#466066",
            "main": "#0F5C66", "accent": "#C2410C",
            "alt_bg": "#0D3B44", "alt_panel": "#15515C", "alt_line": "#236F7D",
            "alt_ink": "#F5FAFA", "alt_muted": "#9EC0C6", "alt_accent": "#FBBF24",
        },
        {
            "name": "晴空靛蓝 · 活力暖橙",
            "bg": "#F5F8FD", "panel": "#FFFFFF", "line": "#DFE7F4",
            "ink": "#0F1D3A", "muted": "#47587A",
            "main": "#1E40AF", "accent": "#C2410C",
            "alt_bg": "#122659", "alt_panel": "#1B377D", "alt_line": "#2B4EA3",
            "alt_ink": "#F7FAFF", "alt_muted": "#A4B6DB", "alt_accent": "#FB923C",
        },
        {
            "name": "鼠尾草绿 · 暖珊瑚",
            "bg": "#F4F8F6", "panel": "#FFFFFF", "line": "#DCE8E2",
            "ink": "#10241C", "muted": "#486157",
            "main": "#166534", "accent": "#C2410C",
            "alt_bg": "#103828", "alt_panel": "#18503A", "alt_line": "#266E52",
            "alt_ink": "#F5FAF7", "alt_muted": "#9EC0B1", "alt_accent": "#FDBA74",
        },
        {
            "name": "暖阳杏白 · 钴蓝 · 明金（Warm Handbook）",
            "bg": "#FAF8F3", "panel": "#FFFFFF", "line": "#E8E2D5",
            "ink": "#151D33", "muted": "#505970",
            "main": "#1D4ED8", "accent": "#B45309",
            "alt_bg": "#12204A", "alt_panel": "#1B2E69", "alt_line": "#2D4796",
            "alt_ink": "#F8FAFF", "alt_muted": "#AAB8DB", "alt_accent": "#FDE047",
        },
        {
            "name": "晨雾青白 · 翡翠青 · 珊瑚橙（Fresh Academy）",
            "bg": "#F4FAF8", "panel": "#FFFFFF", "line": "#DAEAE4",
            "ink": "#0F2420", "muted": "#46615B",
            "main": "#0F766E", "accent": "#C2410C",
            "alt_bg": "#0D2E2B", "alt_panel": "#15423E", "alt_line": "#23635D",
            "alt_ink": "#F5FAF9", "alt_muted": "#9CC0BA", "alt_accent": "#FB923C",
        },
    ],
    "tech-engineering": [
        {
            "name": "曜石极客 · 工程蓝 · 信号炽橙（Motus / Linear Keynote）",
            "bg": "#F7F5F0", "panel": "#FFFFFF", "line": "#E4E0D8",
            "ink": "#111318", "muted": "#4B5260",
            "main": "#0F4C81", "accent": "#E85D2C", "vivid": "#FF6B35",
            "alt_bg": "#0D1117", "alt_panel": "#171D27", "alt_line": "#2A3446",
            "alt_ink": "#F8FAFC", "alt_muted": "#9AA4B2", "alt_accent": "#FF6B35",
        },
        {
            "name": "Stripe午夜紫 · 靛蓝 · 翡翠青",
            "bg": "#F7F6FC", "panel": "#FFFFFF", "line": "#E3E0F2",
            "ink": "#121024", "muted": "#4F4A6E",
            "main": "#4F46E5", "accent": "#0D9488", "vivid": "#2DD4BF",
            "alt_bg": "#0E0C1D", "alt_panel": "#1A1633", "alt_line": "#2F2859",
            "alt_ink": "#F8F7FF", "alt_muted": "#A7A1C9", "alt_accent": "#38BDF8",
        },
        {
            "name": "Vercel曜石 · 翡翠绿 · 亮琥珀",
            "bg": "#F6F9F8", "panel": "#FFFFFF", "line": "#DFE9E6",
            "ink": "#0D1A17", "muted": "#465E58",
            "main": "#047857", "accent": "#D97706", "vivid": "#F59E0B",
            "alt_bg": "#0B1311", "alt_panel": "#14221F", "alt_line": "#253B36",
            "alt_ink": "#F6FAF9", "alt_muted": "#98B0AA", "alt_accent": "#34D399",
        },
        {
            "name": "深空灰蓝 · 电光钴蓝 · 信号橙",
            "bg": "#F7F8FA", "panel": "#FFFFFF", "line": "#E2E6EC",
            "ink": "#0F172A", "muted": "#475569",
            "main": "#1D4ED8", "accent": "#EA580C", "vivid": "#FF6B2B",
            "alt_bg": "#0D1117", "alt_panel": "#161D27", "alt_line": "#2A3544",
            "alt_ink": "#F8FAFC", "alt_muted": "#94A3B8", "alt_accent": "#FB923C",
        },
        {
            "name": "极客曜黑 · 森林绿 · 电光酸柠（Terminal Pro）",
            "bg": "#F6F8F6", "panel": "#FFFFFF", "line": "#DFE6DF",
            "ink": "#101712", "muted": "#4A594E",
            "main": "#15803D", "accent": "#0284C7", "vivid": "#B8E935",
            "alt_bg": "#0B0F0D", "alt_panel": "#141C18", "alt_line": "#26332C",
            "alt_ink": "#F6FAF7", "alt_muted": "#9BAFA2", "alt_accent": "#C8F04B",
        },
        {
            "name": "午夜海蓝 · 电光青 · 绯红（Raycast Glow）",
            "bg": "#F6F9FC", "panel": "#FFFFFF", "line": "#E0E8F2",
            "ink": "#0C1826", "muted": "#475A70",
            "main": "#0369A1", "accent": "#E11D48", "vivid": "#38BDF8",
            "alt_bg": "#081829", "alt_panel": "#102740", "alt_line": "#1E4066",
            "alt_ink": "#F7FBFF", "alt_muted": "#9BB3CC", "alt_accent": "#38BDF8",
        },
    ],
    "academic-defense": [
        {
            "name": "宣纸白 · 书卷墨蓝 · 朱砂印",
            "bg": "#FAF8F4", "panel": "#FFFFFF", "line": "#E5E0D5",
            "ink": "#1C1B19", "muted": "#57534E",
            "main": "#1E3A5F", "accent": "#9B2C2C",
            "alt_bg": "#142236", "alt_panel": "#1E314C", "alt_line": "#324B6E",
            "alt_ink": "#FAF9F6", "alt_muted": "#A6B5C9", "alt_accent": "#F59E0B",
        },
        {
            "name": "云宣白 · 青石松绿 · 赭红",
            "bg": "#F8F9F6", "panel": "#FFFFFF", "line": "#E1E5DC",
            "ink": "#18201C", "muted": "#505C56",
            "main": "#1E4D40", "accent": "#A8462A",
            "alt_bg": "#142B24", "alt_panel": "#1E3D34", "alt_line": "#315C50",
            "alt_ink": "#F8FAF8", "alt_muted": "#A3B8B0", "alt_accent": "#FDBA74",
        },
        {
            "name": "玉版白 · 学术绛紫 · 暖金",
            "bg": "#FAF8FB", "panel": "#FFFFFF", "line": "#E7E1EC",
            "ink": "#1C1624", "muted": "#574E63",
            "main": "#5B21B6", "accent": "#B45309",
            "alt_bg": "#231442", "alt_panel": "#311E59", "alt_line": "#4A3080",
            "alt_ink": "#FAF8FF", "alt_muted": "#BCB2D4", "alt_accent": "#FCD34D",
        },
        {
            "name": "素笺白 · 典雅藏青 · 琥珀",
            "bg": "#F8F9FA", "panel": "#FFFFFF", "line": "#E2E6EA",
            "ink": "#151A22", "muted": "#525B68",
            "main": "#1E3A5F", "accent": "#B45309",
            "alt_bg": "#132136", "alt_panel": "#1D304D", "alt_line": "#304B73",
            "alt_ink": "#F8FAFC", "alt_muted": "#A3B3C9", "alt_accent": "#FBBF24",
        },
        {
            "name": "象牙纸 · 剑桥酒红 · 墨蓝（Classic Thesis）",
            "bg": "#FAF8F6", "panel": "#FFFFFF", "line": "#E8E1DC",
            "ink": "#1E1617", "muted": "#5C4E50",
            "main": "#7F1D1D", "accent": "#1E3A5F",
            "alt_bg": "#241114", "alt_panel": "#361A1E", "alt_line": "#572D34",
            "alt_ink": "#FAF7F7", "alt_muted": "#C9ADB1", "alt_accent": "#FCD34D",
        },
        {
            "name": "霜白纸 · 普鲁士蓝 · 青铜金（ETH Thesis）",
            "bg": "#F7F9FB", "panel": "#FFFFFF", "line": "#DFE6EE",
            "ink": "#101D29", "muted": "#4B5D6E",
            "main": "#0C4A6E", "accent": "#A16207",
            "alt_bg": "#0C2130", "alt_panel": "#143147", "alt_line": "#224D6E",
            "alt_ink": "#F7FAFC", "alt_muted": "#9DB5C9", "alt_accent": "#FBBF24",
        },
    ],
    "analysis-decision": [
        {
            "name": "投委瓷白 · 深藏蓝 · 信号红橙",
            "bg": "#F7F9FC", "panel": "#FFFFFF", "line": "#E1E7F0",
            "ink": "#0F172A", "muted": "#475569",
            "main": "#1B365D", "accent": "#C2410C",
            "alt_bg": "#0E1B2E", "alt_panel": "#172A45", "alt_line": "#284369",
            "alt_ink": "#F8FAFC", "alt_muted": "#9AAEC9", "alt_accent": "#F59E0B",
        },
        {
            "name": "清银白 · 理性深青 · 琥珀金",
            "bg": "#F6FAFA", "panel": "#FFFFFF", "line": "#DDE9E9",
            "ink": "#0F2224", "muted": "#465E61",
            "main": "#0F5257", "accent": "#B45309",
            "alt_bg": "#0B2528", "alt_panel": "#13393D", "alt_line": "#21575D",
            "alt_ink": "#F6FAFA", "alt_muted": "#9BB8BB", "alt_accent": "#FBBF24",
        },
        {
            "name": "云雾白 · 策略靛蓝 · 暖橙",
            "bg": "#F7F8FC", "panel": "#FFFFFF", "line": "#E1E4F0",
            "ink": "#12162E", "muted": "#4C5370",
            "main": "#283593", "accent": "#C2410C",
            "alt_bg": "#13193D", "alt_panel": "#1D2659", "alt_line": "#303E85",
            "alt_ink": "#F8F9FF", "alt_muted": "#A4ADD4", "alt_accent": "#FB923C",
        },
        {
            "name": "瑞士白 · 石墨蓝灰 · 翡翠绿",
            "bg": "#F8FAFC", "panel": "#FFFFFF", "line": "#E2E8F0",
            "ink": "#0F172A", "muted": "#475569",
            "main": "#1E293B", "accent": "#047857",
            "alt_bg": "#0F172A", "alt_panel": "#1E293B", "alt_line": "#334155",
            "alt_ink": "#F8FAFC", "alt_muted": "#94A3B8", "alt_accent": "#34D399",
        },
        {
            "name": "宣白 · 墨绿投研 · 赤铜金（Macro Research）",
            "bg": "#F8F7F2", "panel": "#FFFFFF", "line": "#E5E2D6",
            "ink": "#12211A", "muted": "#4B5E55",
            "main": "#14532D", "accent": "#B45309",
            "alt_bg": "#0F241A", "alt_panel": "#183628", "alt_line": "#28543F",
            "alt_ink": "#F7FAF8", "alt_muted": "#9EB8AA", "alt_accent": "#FBBF24",
        },
        {
            "name": "洁白 · 钴蓝策略 · 绯红预警（IC Alert）",
            "bg": "#F7F9FC", "panel": "#FFFFFF", "line": "#E0E6F0",
            "ink": "#0F182E", "muted": "#4A5670",
            "main": "#1D4ED8", "accent": "#BE123C",
            "alt_bg": "#0F1A36", "alt_panel": "#192952", "alt_line": "#2A4280",
            "alt_ink": "#F8FAFF", "alt_muted": "#A2B2D6", "alt_accent": "#FB7185",
        },
    ],
    "brand-creative": [
        {
            "name": "暖瓷白 · 钴蓝 · 珊瑚橙波普",
            "bg": "#FAF8F5", "panel": "#FFFFFF", "line": "#E8E2D8",
            "ink": "#161514", "muted": "#57534E",
            "main": "#2563EB", "accent": "#DC2626",
            "alt_bg": "#121A33", "alt_panel": "#1C284D", "alt_line": "#2E4078",
            "alt_ink": "#FAF9F6", "alt_muted": "#A9B6DB", "alt_accent": "#FBBF24",
        },
        {
            "name": "清薄荷白 · 翠青 · 活力橘红",
            "bg": "#F5FAF8", "panel": "#FFFFFF", "line": "#DCEAE4",
            "ink": "#10211B", "muted": "#496158",
            "main": "#0D9488", "accent": "#C2410C",
            "alt_bg": "#0E2824", "alt_panel": "#163C36", "alt_line": "#245C53",
            "alt_ink": "#F6FAF8", "alt_muted": "#9EC0B9", "alt_accent": "#FDE047",
        },
        {
            "name": "云白 · 克莱因蓝 · 阳光金",
            "bg": "#F6F8FD", "panel": "#FFFFFF", "line": "#DFE5F5",
            "ink": "#11182E", "muted": "#4B5675",
            "main": "#1D4ED8", "accent": "#B45309",
            "alt_bg": "#101A3B", "alt_panel": "#1A2959", "alt_line": "#2C4287",
            "alt_ink": "#F7F9FF", "alt_muted": "#A6B5DE", "alt_accent": "#FCD34D",
        },
        {
            "name": "晨曦白 · 莓红 · 靛蓝撞色",
            "bg": "#FDF7F8", "panel": "#FFFFFF", "line": "#F0DCE0",
            "ink": "#211116", "muted": "#664852",
            "main": "#BE123C", "accent": "#1D4ED8",
            "alt_bg": "#260E18", "alt_panel": "#3B1626", "alt_line": "#5C253D",
            "alt_ink": "#FFF7F9", "alt_muted": "#D4A7B6", "alt_accent": "#FDBA74",
        },
        {
            "name": "奶油宣白 · 曜黑 · 电光酸柠（Neo-Poster）",
            "bg": "#F7F7F2", "panel": "#FFFFFF", "line": "#E4E4DA",
            "ink": "#121411", "muted": "#50544E",
            "main": "#18181B", "accent": "#15803D",
            "alt_bg": "#0E100D", "alt_panel": "#191C17", "alt_line": "#2D332A",
            "alt_ink": "#F7F8F5", "alt_muted": "#A5ACA2", "alt_accent": "#CCFF00",
        },
        {
            "name": "柔紫瓷白 · 午夜紫 · 炽橙（Pop Magazine）",
            "bg": "#FAF7FC", "panel": "#FFFFFF", "line": "#E8DFF0",
            "ink": "#1C1229", "muted": "#5A4B6E",
            "main": "#5B21B6", "accent": "#C2410C",
            "alt_bg": "#1B0F33", "alt_panel": "#2A184D", "alt_line": "#422778",
            "alt_ink": "#FAF7FF", "alt_muted": "#B8A9D4", "alt_accent": "#FB923C",
        },
    ],
}


def pick_curated_palette(style: str) -> dict[str, str] | None:
    pool = CURATED_PALETTES.get(style)
    return dict(secrets.choice(pool)) if pool else None


def _hsl(value: str) -> tuple[float, float, float]:
    h, l, s = colorsys.rgb_to_hls(*_rgb(value))
    return h * 360.0, l, s


def _hue_diff_deg(a: str, b: str) -> float:
    ha, _, _ = _hsl(a)
    hb, _, _ = _hsl(b)
    d = abs(ha - hb) % 360.0
    return min(d, 360.0 - d)


def _update_manifest_colors(manifest: str, colors: dict[str, str]) -> str:
    """Update theme.colors entries in deck.pptd in place, inserting new tokens like `vivid` cleanly."""
    out = manifest
    missing = []
    for key, value in colors.items():
        pat = rf"(?m)^(\s+{re.escape(key)}:\s*)'#[0-9A-Fa-f]{{6}}'"
        if re.search(pat, out):
            out = re.sub(pat, lambda m, v=value: f"{m.group(1)}'{v}'", out, count=1)
        else:
            missing.append((key, value))
    if missing:
        block = "".join(f"    {k}: '{v}'\n" for k, v in missing)
        if re.search(r"(?m)^(\s+accent:\s*'#[0-9A-Fa-f]{6}'\n)", out):
            out = re.sub(r"(?m)^(\s+accent:\s*'#[0-9A-Fa-f]{6}'\n)", lambda m: m.group(1) + block, out, count=1)
        else:
            out = re.sub(r"(?m)^(\s+colors:\s*\n)", lambda m: m.group(1) + block, out, count=1)
    return out


def apply_curated_preset(colors: dict, preset: dict[str, str]) -> dict:
    """Apply a hand-tuned Best-Match 2–3 colour Light+Dark preset with ZERO forced darkening of theme hues."""
    out = dict(colors)
    dark = _luminance(colors["bg"]) < 0.2
    if dark:
        mapping = {
            "bg": "alt_bg", "panel": "alt_panel", "line": "alt_line",
            "ink": "alt_ink", "muted": "alt_muted", "accent": "alt_accent",
            "alt_bg": "bg", "alt_panel": "panel", "alt_line": "line",
            "alt_ink": "ink", "alt_muted": "muted", "alt_accent": "accent",
        }
    else:
        mapping = {k: k for k in ("bg", "panel", "line", "ink", "muted", "accent",
                                  "alt_bg", "alt_panel", "alt_line", "alt_ink", "alt_muted", "alt_accent")}
    for dst, src in mapping.items():
        if dst in out and src in preset:
            out[dst] = preset[src]
    if "overlay" in out and colors.get("overlay") == colors["bg"]:
        out["overlay"] = out["bg"]
    main = preset.get("main")
    if main:
        out["secondary"] = main
        if "primary" in out and not dark:
            out["primary"] = main
    out["vivid"] = preset.get("vivid") or preset.get("alt_accent") or out.get("accent", "#FF6B2B")
    # Preserve preset theme colours untouched; only guarantee neutral body ink readability on derived surfaces.
    surfaces = [out["bg"]] + ([out["panel"]] if "panel" in out else [])
    for key, ratio in (("muted", 4.5), ("ink", 7.0)):
        if key in out:
            out[key] = _readable(out[key], surfaces, ratio)
    alt = [out[k] for k in ("alt_bg", "alt_panel") if k in out]
    for key, ratio in (("alt_muted", 4.5), ("alt_ink", 7.0)):
        if key in out and alt:
            out[key] = _readable(out[key], alt, ratio)
    return out


def apply_palette(colors: dict, palette: dict) -> tuple[dict, list[str]]:
    """Apply the model's chosen 2–3 subject colours with ZERO forced darkening or hue rewriting.

    Light surfaces stay crisp (L>=0.90) with near-white elevated cards; dark surfaces step cleanly.
    Only neutral body text tokens (ink/muted/alt_ink/alt_muted) are contrast-guarded; main, accent,
    vivid and alt_accent keep the EXACT hex colours requested, with non-destructive usage advice."""
    bad = [k for k in palette if k not in PALETTE_KEYS or not HEX.fullmatch(str(palette[k]))]
    if bad or not palette:
        raise ValueError("palette takes main/accent (plus optional vivid, dark_bg) as '#RRGGBB', "
                         "e.g. {main: '#14532D', accent: '#E85D2C', vivid: '#FF6B35'}")
    out, notes = dict(colors), []
    main = palette.get("main")
    accent = palette.get("accent")
    vivid = palette.get("vivid")
    dark_bg = palette.get("dark_bg")
    dark = _luminance(colors["bg"]) < 0.2

    if dark and "alt_bg" in out and _luminance(out["alt_bg"]) < 0.5:
        # Enable clean light contrast slides inside a dark-primary deck (obsidian + warm ivory contrast rhythm)
        out["alt_bg"] = "#F9F8F5"
        if "alt_panel" in out:
            out["alt_panel"] = "#FFFFFF"
        if "alt_line" in out:
            out["alt_line"] = "#E4E0D8"
        if "alt_ink" in out:
            out["alt_ink"] = "#111318"
        if "alt_muted" in out:
            out["alt_muted"] = "#4B5260"

    if main:
        for surface, share in (("bg", 0.16 if dark else 0.015), ("panel", 0.22 if dark else 0.012),
                               ("line", 0.28 if dark else 0.14)):
            if surface in out:
                out[surface] = _mix(colors[surface], main, share)
        if colors.get("overlay") == colors["bg"]:
            out["overlay"] = out["bg"]
        for surface, share in (("alt_bg", 0.015 if dark else 0.18), ("alt_panel", 0.012 if dark else 0.24),
                               ("alt_line", 0.14 if dark else 0.28)):
            if surface in out:
                out[surface] = _mix(out[surface], main, share)
        out["secondary"] = main
        if "primary" in out and not dark and _luminance(main) < 0.72:
            out["primary"] = main

    if dark_bg:
        if dark:
            out["bg"] = dark_bg
            if "panel" in out:
                out["panel"] = _mix(dark_bg, "#FFFFFF", 0.07)
            if "line" in out:
                out["line"] = _mix(dark_bg, "#FFFFFF", 0.16)
            if "overlay" in out:
                out["overlay"] = dark_bg
        elif "alt_bg" in out:
            out["alt_bg"] = dark_bg
            if "alt_panel" in out:
                out["alt_panel"] = _mix(dark_bg, "#FFFFFF", 0.07)
            if "alt_line" in out:
                out["alt_line"] = _mix(dark_bg, "#FFFFFF", 0.16)

    if accent:
        out["accent"] = accent
    out["vivid"] = vivid or accent or out.get("alt_accent") or out.get("accent", "#FF6B2B")
    if (vivid or accent) and "alt_accent" in out:
        out["alt_accent"] = vivid or accent

    # Contrast-guard ONLY neutral body text tokens; NEVER darken or rewrite the model's theme hues!
    surfaces = [out["bg"]] + ([out["panel"]] if "panel" in out else [])
    for key, ratio in (("muted", 4.5), ("ink", 7.0)):
        if key in out:
            out[key] = _readable(out[key], surfaces, ratio)
    alt = [out[k] for k in ("alt_bg", "alt_panel") if k in out]
    for key, ratio in (("alt_muted", 4.5), ("alt_ink", 7.0)):
        if key in out and alt:
            out[key] = _readable(out[key], alt, ratio)

    # Non-destructive design advice so the model gets the maximum visual punch out of its own exact colours
    if main and _hsl(main)[2] < 0.12:
        notes.append(f"Kept your exact main {main} unchanged (neutral gray). To prevent inner slides from feeling "
                     "plain black-and-white, lean boldly on dark $alt_bg spotlight slides and your vivid $accent/$vivid "
                     "highlights across every page.")
    if main and accent and _hsl(main)[2] >= 0.15 and _hsl(accent)[2] >= 0.15 and _hue_diff_deg(main, accent) < 42:
        notes.append(f"Kept your exact colours unchanged ({main} + {accent}), which are analogous hues (<42° apart). "
                     "Consider pairing a contrasting warm/cool accent if you want stronger 2-colour visual memorability.")
    if accent and not dark:
        light_c = contrast(accent, out["bg"])
        if light_c < 3.5:
            notes.append(f"Kept your exact bright accent {accent} unchanged (contrast {light_c:.1f}:1 on light $bg): "
                         "use it boldly on dark $alt_bg slides, solid badges, progress bars, chart highlights and "
                         "accent strips; keep small body text on light $bg in $ink or $primary.")
    return out, notes

