from __future__ import annotations

import io
from pathlib import Path
from typing import Any

import httpx
from PIL import Image, ImageDraw, ImageFont

from .formatter import format_volume
from .models import PolymarketEvent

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
        return "#22c55e"
    if probability >= 20.0:
        return "#38bdf8"
    return "#94a3b8"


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
    tw, th = _text_size(draw, text, font)
    pad_x = 11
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
    draw.text((left_x + pad_x, top_y + pad_y - 1), text, font=font, fill=text_color)
    return left_x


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
    font_footer = _load_font(font_path, 11)

    width = 580
    pad_x = 20
    pad_y = 18
    inner_w = width - pad_x * 2
    card_pad_x = 16
    card_pad_y = 14
    card_inner_w = inner_w - card_pad_x * 2

    scratch_img = Image.new("RGB", (width, 100), "#0b1120")
    scratch_draw = ImageDraw.Draw(scratch_img)

    title_line_h = _text_size(scratch_draw, "测试Ag", font_title)[1] + 5
    subtitle_line_h = _text_size(scratch_draw, "TestAg", font_subtitle)[1] + 3
    label_line_h = _text_size(scratch_draw, "测试Ag", font_label)[1] + 3
    bar_h = 8

    # Layout calculation pass
    header_h = 38
    y = pad_y + header_h + 12

    card_layouts: list[dict[str, Any]] = []
    for ev in events:
        status_text = "已结算" if ev.closed else "进行中"
        vol_str = format_volume(ev.volume)
        vol_text = f"成交量 {vol_str}" if vol_str else ""

        badges_w = _text_size(scratch_draw, status_text, font_badge)[0] + 22
        if vol_text:
            badges_w += _text_size(scratch_draw, vol_text, font_badge)[0] + 28

        title_max_w = max(180, card_inner_w - badges_w - 12)
        primary_title = ev.translated_title or ev.title
        title_lines = _wrap_text(scratch_draw, primary_title, font_title, title_max_w)

        subtitle_lines: list[str] = []
        if ev.translated_title and ev.translated_title.strip() != ev.title.strip():
            subtitle_lines = _wrap_text(
                scratch_draw, ev.title, font_subtitle, card_inner_w
            )

        outcomes_layout: list[dict[str, Any]] = []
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
        subtitle_block_h = (len(subtitle_lines) * subtitle_line_h + 3) if subtitle_lines else 0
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
                "outcomes": outcomes_layout,
            }
        )
        y += card_h + 10

    footer_h = 22 + (18 if not translated else 0)
    total_h = y + footer_h + pad_y - 4

    # Render pass
    img = Image.new("RGB", (width, total_h), "#0b1120")
    draw = ImageDraw.Draw(img)

    # Header accent bar + title
    draw.rounded_rectangle((pad_x, pad_y + 4, pad_x + 6, pad_y + 28), radius=3, fill="#6366f1")
    header_title = "Polymarket 预测市场"
    draw.text((pad_x + 16, pad_y), header_title, font=font_header, fill="#f8fafc")

    if query.strip():
        ht_w = _text_size(draw, header_title, font_header)[0]
        q_max_w = max(140, inner_w - ht_w - 36)
        q_text = _ellipsize(draw, f"检索词：{query.strip()}", font_query, q_max_w)
        q_w, _ = _text_size(draw, q_text, font_query)
        draw.text((width - pad_x - q_w, pad_y + 8), q_text, font=font_query, fill="#94a3b8")

    draw.line(
        (pad_x, pad_y + header_h - 4, width - pad_x, pad_y + header_h - 4),
        fill="#1e293b",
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
            fill="#131c31",
            outline="#24324d",
            width=1,
        )

        # Badges on top-right
        cur_right = width - pad_x - card_pad_x
        badge_y = c_top + card_pad_y + 2
        if card["vol_text"]:
            cur_right = (
                _draw_pill(
                    draw,
                    cur_right,
                    badge_y,
                    card["vol_text"],
                    font_badge,
                    fill="#122842",
                    outline="#234e78",
                    text_color="#7dd3fc",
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
                fill="#1e293b",
                outline="#334155",
                text_color="#cbd5e1",
            )
        else:
            _draw_pill(
                draw,
                cur_right,
                badge_y,
                card["status_text"],
                font_badge,
                fill="#123026",
                outline="#1e5c42",
                text_color="#4ade80",
            )

        # Title
        cur_y = c_top + card_pad_y
        text_x = pad_x + card_pad_x
        for t_line in card["title_lines"]:
            draw.text((text_x, cur_y), t_line, font=font_title, fill="#f1f5f9")
            cur_y += title_line_h

        cur_y = c_top + card_pad_y + card["title_block_h"]
        for s_line in card["subtitle_lines"]:
            draw.text((text_x, cur_y), s_line, font=font_subtitle, fill="#64748b")
            cur_y += subtitle_line_h

        cur_y = c_top + card_pad_y + card["title_block_h"] + card["subtitle_block_h"] + 10

        # Outcomes & probability bars
        for idx, o_layout in enumerate(card["outcomes"]):
            if idx > 0:
                cur_y += 9
            pct = o_layout["pct"]
            pct_str = o_layout["pct_str"]
            color = _bar_color(pct)

            pct_w, _ = _text_size(draw, pct_str, font_pct)
            draw.text(
                (width - pad_x - card_pad_x - pct_w, cur_y - 1),
                pct_str,
                font=font_pct,
                fill=color,
            )

            for l_line in o_layout["label_lines"]:
                draw.text((text_x, cur_y), l_line, font=font_label, fill="#cbd5e1")
                cur_y += label_line_h

            bar_top = cur_y + 3
            bar_left = text_x
            bar_right = width - pad_x - card_pad_x
            draw.rounded_rectangle(
                (bar_left, bar_top, bar_right, bar_top + bar_h),
                radius=4,
                fill="#1e293b",
            )
            if pct > 0:
                fill_w = max(8, int(round((bar_right - bar_left) * (pct / 100.0))))
                draw.rounded_rectangle(
                    (bar_left, bar_top, min(bar_right, bar_left + fill_w), bar_top + bar_h),
                    radius=4,
                    fill=color,
                )
            cur_y = bar_top + bar_h

    # Footer
    footer_y = y + 2
    draw.text((pad_x, footer_y), "数据来源: Polymarket", font=font_footer, fill="#64748b")
    right_note = "实时隐含概率"
    rn_w, _ = _text_size(draw, right_note, font_footer)
    draw.text((width - pad_x - rn_w, footer_y), right_note, font=font_footer, fill="#64748b")
    if not translated:
        draw.text(
            (pad_x, footer_y + 18),
            "提示：配置 LLM Provider 后可自动中译英检索并翻译盘口",
            font=font_footer,
            fill="#94a3b8",
        )

    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=78, optimize=True, subsampling=2)
    return buf.getvalue()
