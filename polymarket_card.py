from __future__ import annotations

import io
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
from PIL import Image, ImageDraw, ImageFont

from .formatter import format_volume
from .models import PolymarketEvent, PolymarketOutcome

_FONT_EXTENSIONS = (".ttf", ".ttc", ".otf")
_CJK_FONT_HINTS = (
    "noto",
    "cjk",
    "han",
    "wqy",
    "hei",
    "pingfang",
    "yahei",
    "msyh",
    "sim",
    "sc",
    "cn",
    "zh",
    "fallback",
)
_STATIC_REGULAR_CANDIDATES = (
    # Linux Noto / WenQuanYi / Droid
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/google-noto-cjk/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansSC-Regular.ttf",
    "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/wqy-microhei/wqy-microhei.ttc",
    "/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf",
    # Windows
    "C:/Windows/Fonts/msyh.ttc",
    "C:/Windows/Fonts/simhei.ttf",
    "C:/Windows/Fonts/Deng.ttf",
    # macOS
    "/System/Library/Fonts/PingFang.ttc",
    "/System/Library/Fonts/STHeiti Light.ttc",
)
_STATIC_BOLD_CANDIDATES = (
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/noto-cjk/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/google-noto-cjk/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansSC-Bold.ttf",
    "C:/Windows/Fonts/msyhbd.ttc",
    "C:/Windows/Fonts/Dengb.ttf",
)
_FONT_DOWNLOAD_URLS = (
    "https://cdn.jsdelivr.net/gh/google/fonts@main/ofl/notosanssc/NotoSansSC%5Bwght%5D.ttf",
    "https://github.com/google/fonts/raw/main/ofl/notosanssc/NotoSansSC%5Bwght%5D.ttf",
)

_POSITIVE_LABELS = {"yes", "是", "up", "涨", "上涨", "高于", "支持", "通过"}
_NEGATIVE_LABELS = {"no", "否", "down", "跌", "下跌", "低于", "反对", "不通过"}

# Refined obsidian-slate dark palette for crisp legibility on mobile & desktop
_THEME_BG = "#0b0f17"
_THEME_CARD_BG = "#131924"
_THEME_CARD_BORDER = "#242e40"
_THEME_CHART_BG = "#0d121b"
_THEME_CHART_BORDER = "#1f293b"
_THEME_DIVIDER = "#1e2738"
_THEME_GRID = "#1c2536"
_THEME_GRID_BASE = "#2a374e"
_THEME_ACCENT = "#3b82f6"

_THEME_TEXT_PRIMARY = "#f8fafc"
_THEME_TEXT_LABEL = "#dce4f0"
_THEME_TEXT_MUTED = "#8b9ab0"
_THEME_TEXT_SUBTLE = "#7c8ca3"

_THEME_BADGE_ACTIVE_BG = "#0e2922"
_THEME_BADGE_ACTIVE_BORDER = "#1c5443"
_THEME_BADGE_ACTIVE_TEXT = "#34d399"

_THEME_BADGE_CLOSED_BG = "#1b2230"
_THEME_BADGE_CLOSED_BORDER = "#313c52"
_THEME_BADGE_CLOSED_TEXT = "#a3b1c6"

_THEME_BADGE_VOL_BG = "#132238"
_THEME_BADGE_VOL_BORDER = "#24436b"
_THEME_BADGE_VOL_TEXT = "#93c5fd"

_THEME_BAR_TRACK = "#1b2434"
_THEME_POS = "#34d399"
_THEME_NEG = "#fb7185"

_SERIES_PALETTE = (
    "#38bdf8",  # Sky Azure
    "#fbbf24",  # Warm Amber
    "#34d399",  # Mint Emerald
    "#c084fc",  # Soft Orchid
    "#fb7185",  # Coral Rose
    "#2dd4bf",  # Bright Teal
)
_UTC8 = timezone(timedelta(hours=8))


def _first_existing(paths: tuple[str, ...]) -> str | None:
    for raw in paths:
        p = Path(raw)
        if p.is_file():
            return str(p)
    return None


def _scan_dir_for_cjk_font(root: Path) -> str | None:
    if not root.is_dir():
        return None
    try:
        for path in sorted(root.rglob("*")):
            if not path.is_file() or path.suffix.lower() not in _FONT_EXTENSIONS:
                continue
            name_low = path.name.lower()
            if any(hint in name_low for hint in _CJK_FONT_HINTS):
                return str(path)
    except OSError:
        return None
    return None


def find_cjk_font(data_dir: Path | None = None) -> tuple[str | None, str | None]:
    """Locate regular and bold CJK font files on disk."""
    if data_dir is not None:
        font_dir = Path(data_dir) / "fonts"
        if font_dir.is_dir():
            for path in sorted(font_dir.iterdir()):
                if path.is_file() and path.suffix.lower() in _FONT_EXTENSIONS:
                    p_str = str(path)
                    return p_str, p_str

    regular = _first_existing(_STATIC_REGULAR_CANDIDATES)
    if regular is None:
        for scan_root in (Path("/usr/share/fonts"), Path("/AstrBot")):
            regular = _scan_dir_for_cjk_font(scan_root)
            if regular is not None:
                break

    if regular is None:
        return None, None

    bold = _first_existing(_STATIC_BOLD_CANDIDATES) or regular
    return regular, bold


async def ensure_cjk_font(
    data_dir: Path,
    http_client: httpx.AsyncClient,
) -> tuple[str | None, str | None]:
    """Return local CJK fonts, downloading Noto Sans SC once if none exist."""
    regular, bold = find_cjk_font(data_dir)
    if regular is not None:
        return regular, bold

    font_dir = Path(data_dir) / "fonts"
    target_path = font_dir / "NotoSansSC-Regular.ttf"
    for url in _FONT_DOWNLOAD_URLS:
        try:
            resp = await http_client.get(url)
            resp.raise_for_status()
            if len(resp.content) > 100_000:
                font_dir.mkdir(parents=True, exist_ok=True)
                target_path.write_bytes(resp.content)
                p_str = str(target_path)
                return p_str, p_str
        except Exception:
            continue

    return None, None


def _load_font(path: str, size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(path, size=size)


def _text_size(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont,
) -> tuple[int, int]:
    bbox = draw.textbbox((0, 0), text or " ", font=font)
    return int(bbox[2] - bbox[0]), int(bbox[3] - bbox[1])


def _wrap_text(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont,
    max_width: int,
) -> list[str]:
    cleaned = " ".join(text.split())
    if not cleaned:
        return []
    lines: list[str] = []
    current = ""
    for ch in cleaned:
        candidate = current + ch
        w, _ = _text_size(draw, candidate, font)
        if w <= max_width or not current:
            current = candidate
        else:
            lines.append(current.rstrip())
            current = ch.lstrip()
    if current:
        lines.append(current.rstrip())
    return lines


def _ellipsize(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont,
    max_width: int,
) -> str:
    if _text_size(draw, text, font)[0] <= max_width:
        return text
    suffix = "..."
    trimmed = text
    while trimmed and _text_size(draw, trimmed + suffix, font)[0] > max_width:
        trimmed = trimmed[:-1]
    return (trimmed + suffix) if trimmed else suffix


def _bar_color(probability: float) -> str:
    if probability >= 50.0:
        return _THEME_POS
    if probability >= 20.0:
        return "#38bdf8"
    return _THEME_TEXT_MUTED


def _is_binary_event(outcomes: list[PolymarketOutcome]) -> bool:
    if len(outcomes) != 2:
        return False
    labels_norm = {o.label.strip().lower() for o in outcomes}
    if labels_norm <= (_POSITIVE_LABELS | _NEGATIVE_LABELS):
        return True
    if outcomes[0].volume > 0 and outcomes[0].volume == outcomes[1].volume:
        return True
    return False


def _series_color(label: str, index: int, is_binary: bool) -> str:
    norm = label.strip().lower()
    if norm in _POSITIVE_LABELS:
        return _THEME_POS
    if norm in _NEGATIVE_LABELS:
        return _THEME_NEG
    if is_binary and index == 0:
        return _THEME_POS
    if is_binary and index == 1:
        return _THEME_NEG
    return _SERIES_PALETTE[index % len(_SERIES_PALETTE)]


def _hex_to_rgba(color: str, alpha: int = 255) -> tuple[int, int, int, int]:
    cleaned = color.lstrip("#")
    r = int(cleaned[0:2], 16)
    g = int(cleaned[2:4], 16)
    b = int(cleaned[4:6], 16)
    return (r, g, b, alpha)


def _pick_y_max(max_val: float, is_binary: bool, plotted_count: int) -> int:
    if is_binary and plotted_count >= 2:
        return 100
    target = max_val * 1.12
    for step in (20, 40, 50, 60, 80, 100):
        if step >= target:
            return step
    return 100


def _format_axis_time(ts: int, span_seconds: int) -> str:
    dt = datetime.fromtimestamp(ts, tz=_UTC8)
    if span_seconds < 48 * 3600:
        return dt.strftime("%m-%d %H:%M")
    if span_seconds <= 180 * 86400:
        return dt.strftime("%m-%d")
    return dt.strftime("%y-%m")


def _draw_dashed_hline(
    draw: ImageDraw.ImageDraw,
    x1: int,
    x2: int,
    y: int,
    fill: str,
    dash: int = 4,
    gap: int = 4,
) -> None:
    x = x1
    while x < x2:
        seg_end = min(x2, x + dash)
        draw.line((x, y, seg_end, y), fill=fill, width=1)
        x += dash + gap


def _draw_pill(
    draw: ImageDraw.ImageDraw,
    right_x: int,
    top_y: int,
    text: str,
    font: ImageFont.FreeTypeFont,
    fill: str,
    outline: str,
    text_color: str,
) -> int:
    bbox = draw.textbbox((0, 0), text or " ", font=font)
    tw = int(bbox[2] - bbox[0])
    th = int(bbox[3] - bbox[1])
    pad_x = 10
    pad_y = 5
    pill_w = tw + pad_x * 2
    pill_h = th + pad_y * 2
    left_x = right_x - pill_w
    draw.rounded_rectangle(
        (left_x, top_y, right_x, top_y + pill_h),
        radius=pill_h // 2,
        fill=fill,
        outline=outline,
        width=1,
    )
    text_x = left_x + pad_x - int(bbox[0])
    text_y = top_y + (pill_h - th) // 2 - int(bbox[1])
    draw.text((text_x, text_y), text, font=font, fill=text_color)
    return left_x


def _render_line_chart_block(
    img: Image.Image,
    draw: ImageDraw.ImageDraw,
    *,
    x: int,
    y: int,
    w: int,
    chart_h: int,
    outcomes: list[PolymarketOutcome],
    is_binary: bool,
    font_legend: ImageFont.FreeTypeFont,
    font_legend_pct: ImageFont.FreeTypeFont,
    font_axis: ImageFont.FreeTypeFont,
) -> None:
    """Render legend + Polymarket-style multi-series probability trend line chart."""
    col_gap = 14
    col_w = (w - col_gap) // 2
    row_h = 21
    num_rows = (len(outcomes) + 1) // 2

    # 1. Legend (2-column compact grid, ordered by volume descending)
    for idx, outcome in enumerate(outcomes):
        row = idx // 2
        col = idx % 2
        cell_x = x + col * (col_w + col_gap)
        cell_y = y + row * row_h
        color = _series_color(outcome.label, idx, is_binary)

        # Crisp vertical color indicator bar (avoids 1x circle aliasing)
        draw.rounded_rectangle(
            (cell_x + 1, cell_y + 4, cell_x + 5, cell_y + 15),
            radius=2,
            fill=color,
        )

        pct = max(0.0, min(100.0, outcome.probability))
        pct_str = f"{pct:.1f}%"
        pct_w, _ = _text_size(draw, pct_str, font_legend_pct)
        pct_x = cell_x + col_w - pct_w
        draw.text((pct_x, cell_y + 1), pct_str, font=font_legend_pct, fill=color)

        right_reserved = pct_w + 6
        vol_tag = "" if is_binary else format_volume(outcome.volume)
        if vol_tag:
            vol_w, _ = _text_size(draw, vol_tag, font_axis)
            vol_x = pct_x - vol_w - 6
            draw.text(
                (vol_x, cell_y + 3), vol_tag, font=font_axis, fill=_THEME_TEXT_SUBTLE
            )
            right_reserved += vol_w + 8

        label_x = cell_x + 11
        label_max_w = max(48, col_w - 11 - right_reserved)
        label_text = _ellipsize(draw, outcome.label, font_legend, label_max_w)
        draw.text(
            (label_x, cell_y + 1),
            label_text,
            font=font_legend,
            fill=_THEME_TEXT_LABEL,
        )

    chart_top = y + num_rows * row_h + 7

    # 2. Recessed chart box
    draw.rounded_rectangle(
        (x, chart_top, x + w, chart_top + chart_h),
        radius=10,
        fill=_THEME_CHART_BG,
        outline=_THEME_CHART_BORDER,
        width=1,
    )

    plot_left = 10
    plot_right = w - 42
    plot_top = 12
    plot_bottom = chart_h - 24

    plotted = [(idx, o) for idx, o in enumerate(outcomes) if len(o.history) >= 2]
    all_probs = [p for _, o in plotted for _, p in o.history] + [
        o.probability for o in outcomes
    ]
    max_val = max(all_probs, default=50.0)
    y_max = _pick_y_max(max_val, is_binary=is_binary, plotted_count=len(plotted))

    # Y-axis dashed gridlines + right labels
    for frac in (0.0, 0.25, 0.5, 0.75, 1.0):
        gy = int(round(chart_top + plot_bottom - frac * (plot_bottom - plot_top)))
        if frac == 0.0:
            draw.line(
                (x + plot_left, gy, x + plot_right, gy),
                fill=_THEME_GRID_BASE,
                width=1,
            )
        else:
            _draw_dashed_hline(
                draw, x + plot_left, x + plot_right, gy, fill=_THEME_GRID
            )
        tick_label = f"{int(round(y_max * frac))}%"
        tw, th = _text_size(draw, tick_label, font_axis)
        draw.text(
            (x + w - 6 - tw, gy - th // 2 - 1),
            tick_label,
            font=font_axis,
            fill=_THEME_TEXT_MUTED,
        )

    # X-axis timestamps
    all_ts = [t for _, o in plotted for t, _ in o.history]
    t_min = min(all_ts)
    t_max = max(all_ts)
    if t_max <= t_min:
        t_max = t_min + 3600
    span = t_max - t_min

    for frac in (0.0, 1.0 / 3.0, 2.0 / 3.0, 1.0):
        ts_val = int(round(t_min + frac * span))
        t_str = _format_axis_time(ts_val, span)
        tw, _ = _text_size(draw, t_str, font_axis)
        cx = x + plot_left + frac * (plot_right - plot_left) - tw / 2.0
        clamped_x = int(round(max(x + plot_left, min(x + plot_right - tw, cx))))
        draw.text(
            (clamped_x, chart_top + plot_bottom + 6),
            t_str,
            font=font_axis,
            fill=_THEME_TEXT_MUTED,
        )

    # 3. 2x supersampled anti-aliased lines + soft area tint + glowing endpoints
    scale = 2
    overlay = Image.new("RGBA", (w * scale, chart_h * scale), (0, 0, 0, 0))
    ov_draw = ImageDraw.Draw(overlay)

    # Draw in reverse order so #1 highest-volume curve renders cleanly on top
    for idx, o in reversed(plotted):
        color_hex = _series_color(o.label, idx, is_binary)
        pts: list[tuple[float, float]] = []
        for t, p in o.history:
            px = (
                plot_left
                + ((t - t_min) / float(span)) * (plot_right - plot_left)
            ) * scale
            p_clamped = max(0.0, min(float(y_max), float(p)))
            py = (
                plot_bottom
                - (p_clamped / float(y_max)) * (plot_bottom - plot_top)
            ) * scale
            pts.append((px, py))

        if len(pts) < 2:
            continue

        if len(plotted) == 1:
            poly_pts = pts + [
                (pts[-1][0], float(plot_bottom * scale)),
                (pts[0][0], float(plot_bottom * scale)),
            ]
            ov_draw.polygon(poly_pts, fill=_hex_to_rgba(color_hex, 30))

        stroke_w = 5 if idx == 0 else 4
        ov_draw.line(
            pts,
            fill=_hex_to_rgba(color_hex, 255),
            width=stroke_w,
            joint="curve",
        )

        end_x, end_y = pts[-1]
        ov_draw.ellipse(
            (end_x - 10, end_y - 10, end_x + 10, end_y + 10),
            fill=_hex_to_rgba(color_hex, 56),
        )
        ov_draw.ellipse(
            (end_x - 7, end_y - 7, end_x + 7, end_y + 7),
            fill=_hex_to_rgba(_THEME_CHART_BG, 255),
        )
        ov_draw.ellipse(
            (end_x - 5, end_y - 5, end_x + 5, end_y + 5),
            fill=_hex_to_rgba(color_hex, 255),
        )

    overlay_1x = overlay.resize((w, chart_h), Image.Resampling.LANCZOS)
    patch = img.crop((x, chart_top, x + w, chart_top + chart_h)).convert("RGBA")
    composited = Image.alpha_composite(patch, overlay_1x).convert("RGB")
    img.paste(composited, (x, chart_top))


def render_polymarket_card_image(
    events: list[PolymarketEvent],
    query: str = "",
    translated: bool = True,
    font_path: str | None = None,
    bold_font_path: str | None = None,
) -> bytes:
    """Render Polymarket prediction market events into a dark-theme JPEG card."""
    if font_path is None:
        reg_found, bold_found = find_cjk_font()
        font_path = reg_found
        bold_font_path = bold_font_path or bold_found

    if not font_path:
        raise RuntimeError("No CJK font available for card rendering")
    bold_path = bold_font_path or font_path

    font_header = _load_font(bold_path, 21)
    font_query = _load_font(font_path, 12)
    font_title = _load_font(bold_path, 16)
    font_subtitle = _load_font(font_path, 11)
    font_badge = _load_font(bold_path, 11)
    font_label = _load_font(font_path, 13)
    font_pct = _load_font(bold_path, 14)
    font_legend = _load_font(font_path, 12)
    font_legend_pct = _load_font(bold_path, 12)
    font_axis = _load_font(font_path, 10)
    font_footer = _load_font(font_path, 11)

    width = 580
    pad_x = 20
    pad_y = 18
    inner_w = width - pad_x * 2
    card_pad_x = 16
    card_pad_y = 14
    card_inner_w = inner_w - card_pad_x * 2

    scratch_img = Image.new("RGB", (width, 100), _THEME_BG)
    scratch_draw = ImageDraw.Draw(scratch_img)

    title_line_h = _text_size(scratch_draw, "测试Ag", font_title)[1] + 5
    subtitle_line_h = _text_size(scratch_draw, "TestAg", font_subtitle)[1] + 3
    label_line_h = _text_size(scratch_draw, "测试Ag", font_label)[1] + 3
    bar_h = 8
    chart_h = 164

    # Layout calculation pass
    header_h = 38
    y = pad_y + header_h + 12
    any_chart = False

    card_layouts: list[dict[str, Any]] = []
    for ev in events:
        status_text = "已结算" if ev.closed else "进行中"
        vol_str = format_volume(ev.volume)
        vol_text = f"成交量 {vol_str}" if vol_str else ""

        badges_w = _text_size(scratch_draw, status_text, font_badge)[0] + 20
        if vol_text:
            badges_w += _text_size(scratch_draw, vol_text, font_badge)[0] + 26

        title_max_w = max(180, card_inner_w - badges_w - 12)
        primary_title = ev.translated_title or ev.title
        title_lines = _wrap_text(scratch_draw, primary_title, font_title, title_max_w)

        subtitle_lines: list[str] = []
        if ev.translated_title and ev.translated_title.strip() != ev.title.strip():
            subtitle_lines = _wrap_text(
                scratch_draw, ev.title, font_subtitle, card_inner_w
            )

        has_chart = any(len(o.history) >= 2 for o in ev.outcomes)
        is_binary = _is_binary_event(ev.outcomes)
        if has_chart:
            any_chart = True

        outcomes_layout: list[dict[str, Any]] = []
        if has_chart:
            num_rows = (len(ev.outcomes) + 1) // 2
            outcomes_h = num_rows * 21 + 7 + chart_h
        else:
            outcomes_h = 0
            for idx, outcome in enumerate(ev.outcomes):
                pct = max(0.0, min(100.0, outcome.probability))
                pct_str = f"{pct:.1f}%"
                pct_w = _text_size(scratch_draw, pct_str, font_pct)[0]
                label_lines = _wrap_text(
                    scratch_draw,
                    outcome.label,
                    font_label,
                    max(150, card_inner_w - pct_w - 12),
                )
                block_h = len(label_lines) * label_line_h + 5 + bar_h
                if idx > 0:
                    outcomes_h += 9
                outcomes_h += block_h
                outcomes_layout.append(
                    {
                        "label_lines": label_lines,
                        "pct": pct,
                        "pct_str": pct_str,
                        "block_h": block_h,
                    }
                )

        title_block_h = max(24, len(title_lines) * title_line_h)
        subtitle_block_h = (
            (len(subtitle_lines) * subtitle_line_h + 3) if subtitle_lines else 0
        )
        card_h = (
            card_pad_y
            + title_block_h
            + subtitle_block_h
            + 10
            + outcomes_h
            + card_pad_y
        )
        card_layouts.append(
            {
                "event": ev,
                "top": y,
                "height": card_h,
                "status_text": status_text,
                "vol_text": vol_text,
                "title_lines": title_lines,
                "title_block_h": title_block_h,
                "subtitle_lines": subtitle_lines,
                "subtitle_block_h": subtitle_block_h,
                "has_chart": has_chart,
                "is_binary": is_binary,
                "outcomes": outcomes_layout,
            }
        )
        y += card_h + 10

    footer_h = 22 + (18 if not translated else 0)
    total_h = y + footer_h + pad_y - 4

    # Render pass
    img = Image.new("RGB", (width, total_h), _THEME_BG)
    draw = ImageDraw.Draw(img)

    # Header accent bar + title
    draw.rounded_rectangle(
        (pad_x, pad_y + 4, pad_x + 5, pad_y + 28), radius=2, fill=_THEME_ACCENT
    )
    header_title = "事件概率一览"
    draw.text(
        (pad_x + 15, pad_y),
        header_title,
        font=font_header,
        fill=_THEME_TEXT_PRIMARY,
    )

    if query.strip():
        ht_w = _text_size(draw, header_title, font_header)[0]
        q_max_w = max(140, inner_w - ht_w - 36)
        q_text = _ellipsize(draw, f"检索词：{query.strip()}", font_query, q_max_w)
        q_w, _ = _text_size(draw, q_text, font_query)
        draw.text(
            (width - pad_x - q_w, pad_y + 8),
            q_text,
            font=font_query,
            fill=_THEME_TEXT_MUTED,
        )

    draw.line(
        (pad_x, pad_y + header_h - 4, width - pad_x, pad_y + header_h - 4),
        fill=_THEME_DIVIDER,
        width=1,
    )

    # Event cards
    for card in card_layouts:
        ev = card["event"]
        c_top = card["top"]
        c_bottom = c_top + card["height"]
        draw.rounded_rectangle(
            (pad_x, c_top, width - pad_x, c_bottom),
            radius=16,
            fill=_THEME_CARD_BG,
            outline=_THEME_CARD_BORDER,
            width=1,
        )

        # Badges on top-right
        cur_right = width - pad_x - card_pad_x
        badge_y = c_top + card_pad_y + 1
        if card["vol_text"]:
            cur_right = (
                _draw_pill(
                    draw,
                    cur_right,
                    badge_y,
                    card["vol_text"],
                    font_badge,
                    fill=_THEME_BADGE_VOL_BG,
                    outline=_THEME_BADGE_VOL_BORDER,
                    text_color=_THEME_BADGE_VOL_TEXT,
                )
                - 8
            )
        if ev.closed:
            _draw_pill(
                draw,
                cur_right,
                badge_y,
                card["status_text"],
                font_badge,
                fill=_THEME_BADGE_CLOSED_BG,
                outline=_THEME_BADGE_CLOSED_BORDER,
                text_color=_THEME_BADGE_CLOSED_TEXT,
            )
        else:
            _draw_pill(
                draw,
                cur_right,
                badge_y,
                card["status_text"],
                font_badge,
                fill=_THEME_BADGE_ACTIVE_BG,
                outline=_THEME_BADGE_ACTIVE_BORDER,
                text_color=_THEME_BADGE_ACTIVE_TEXT,
            )

        # Title & subtitle
        cur_y = c_top + card_pad_y
        text_x = pad_x + card_pad_x
        for t_line in card["title_lines"]:
            draw.text(
                (text_x, cur_y),
                t_line,
                font=font_title,
                fill=_THEME_TEXT_PRIMARY,
            )
            cur_y += title_line_h

        cur_y = c_top + card_pad_y + card["title_block_h"]
        for s_line in card["subtitle_lines"]:
            draw.text(
                (text_x, cur_y),
                s_line,
                font=font_subtitle,
                fill=_THEME_TEXT_MUTED,
            )
            cur_y += subtitle_line_h

        cur_y = (
            c_top + card_pad_y + card["title_block_h"] + card["subtitle_block_h"] + 10
        )

        if card["has_chart"]:
            _render_line_chart_block(
                img,
                draw,
                x=text_x,
                y=cur_y,
                w=card_inner_w,
                chart_h=chart_h,
                outcomes=ev.outcomes,
                is_binary=card["is_binary"],
                font_legend=font_legend,
                font_legend_pct=font_legend_pct,
                font_axis=font_axis,
            )
        else:
            # Fallback: horizontal probability bars
            is_binary = card["is_binary"]
            for idx, o_layout in enumerate(card["outcomes"]):
                if idx > 0:
                    cur_y += 9
                pct = o_layout["pct"]
                pct_str = o_layout["pct_str"]
                outcome_obj = ev.outcomes[idx]
                color = (
                    _series_color(outcome_obj.label, idx, is_binary)
                    if is_binary
                    else _bar_color(pct)
                )

                pct_w, _ = _text_size(draw, pct_str, font_pct)
                draw.text(
                    (width - pad_x - card_pad_x - pct_w, cur_y - 1),
                    pct_str,
                    font=font_pct,
                    fill=color,
                )

                for l_line in o_layout["label_lines"]:
                    draw.text(
                        (text_x, cur_y),
                        l_line,
                        font=font_label,
                        fill=_THEME_TEXT_LABEL,
                    )
                    cur_y += label_line_h

                bar_top = cur_y + 3
                bar_left = text_x
                bar_right = width - pad_x - card_pad_x
                draw.rounded_rectangle(
                    (bar_left, bar_top, bar_right, bar_top + bar_h),
                    radius=4,
                    fill=_THEME_BAR_TRACK,
                )
                if pct > 0:
                    fill_w = max(
                        8, int(round((bar_right - bar_left) * (pct / 100.0)))
                    )
                    draw.rounded_rectangle(
                        (
                            bar_left,
                            bar_top,
                            min(bar_right, bar_left + fill_w),
                            bar_top + bar_h,
                        ),
                        radius=4,
                        fill=color,
                    )
                cur_y = bar_top + bar_h

    # Footer
    footer_y = y + 2
    right_note = "概率趋势 · 按成交量排序" if any_chart else "实时隐含概率"
    rn_w, _ = _text_size(draw, right_note, font_footer)
    draw.text(
        (width - pad_x - rn_w, footer_y),
        right_note,
        font=font_footer,
        fill=_THEME_TEXT_MUTED,
    )
    if not translated:
        draw.text(
            (pad_x, footer_y + 18),
            "提示：配置 LLM Provider 后可自动中译英检索并翻译内容",
            font=font_footer,
            fill=_THEME_TEXT_SUBTLE,
        )

    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=74, optimize=True, subsampling=1)
    return buf.getvalue()
