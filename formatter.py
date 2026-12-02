from __future__ import annotations

from .models import PolymarketEvent, QuoteResult

_PLAIN_DIVIDER = "──────────────"

_SOURCE_LABELS = {
    "okx_spot": "OKX",
    "okx_perp": "OKX",
    "binance_vision_spot": "Binance",
    "binance_futures": "Binance",
    "gate_spot": "Gate",
    "gate_perp": "Gate",
    "eastmoney": "东财",
    "tencent": "腾讯",
    "sina": "新浪",
}


def format_source_label(source: str) -> str:
    if not source:
        return ""
    return _SOURCE_LABELS.get(source, source)


def format_price(price: float, currency: str = "$") -> str:
    """Format market price with appropriate thousands separators and decimals."""
    abs_p = abs(price)
    if abs_p >= 1000:
        num_str = f"{price:,.2f}"
    elif abs_p >= 1:
        num_str = f"{price:,.2f}"
    elif abs_p == 0:
        num_str = "0.00"
    elif abs_p >= 0.01:
        num_str = f"{price:.4f}".rstrip("0").rstrip(".")
        if "." in num_str and len(num_str.split(".")[1]) < 2:
            num_str = f"{price:.2f}"
    else:
        # Micro-cap tokens (e.g. PEPE, SHIB)
        num_str = f"{price:.8f}".rstrip("0").rstrip(".")
    return f"{currency}{num_str}"


def _split_change_icon(
    change_pct: float,
    color_style: str = "cn",
    icon_style: str = "circle",
) -> tuple[str, str]:
    """Return (icon, percentage_str) for a percentage change."""
    is_cn = color_style != "us"
    if icon_style == "square":
        up, down, flat = ("🟥", "🟩", "⬜") if is_cn else ("🟩", "🟥", "⬜")
    elif icon_style == "arrow":
        up, down, flat = "▲", "▼", "—"
    elif icon_style == "trend":
        up, down, flat = "📈", "📉", "➖"
    elif icon_style == "none":
        up, down, flat = "", "", ""
    else:
        up, down, flat = ("🔴", "🟢", "⚪") if is_cn else ("🟢", "🔴", "⚪")

    if change_pct > 0:
        return up, f"+{change_pct:.2f}%"
    if change_pct < 0:
        return down, f"{change_pct:.2f}%"
    return flat, "0.00%"


def format_change(
    change_pct: float,
    color_style: str = "cn",
    icon_style: str = "circle",
) -> str:
    """Format 24h/daily percentage change with configurable color and icon style."""
    icon, pct_str = _split_change_icon(
        change_pct,
        color_style=color_style,
        icon_style=icon_style,
    )
    return f"{icon}{pct_str}"


def format_label(display_name: str, market: str, contract_type: str) -> str:
    if market == "crypto" and contract_type == "perp":
        return f"{display_name}[合约]"
    return display_name


def format_quote_line(
    quote: QuoteResult,
    color_style: str = "cn",
    show_source: bool = True,
    icon_style: str = "circle",
) -> str:
    label = format_label(quote.display_name, quote.market, quote.contract_type)
    price_str = format_price(quote.price, quote.currency)
    icon, pct_str = _split_change_icon(
        quote.change_pct,
        color_style=color_style,
        icon_style=icon_style,
    )
    if icon:
        line = f"{icon} {label}  {price_str}  {pct_str}"
    else:
        line = f"{label}  {price_str}  {pct_str}"
    if show_source and quote.source:
        src_label = format_source_label(quote.source)
        if src_label:
            line = f"{line} [{src_label}]"
    return line


def _escape_md_cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def _format_source_footer(quotes: list[QuoteResult]) -> str:
    seen: list[str] = []
    for q in quotes:
        if q.source:
            label = format_source_label(q.source)
            if label and label not in seen:
                seen.append(label)
    if not seen:
        return ""
    return f"📡 来源: {' · '.join(seen)}"


def _collect_notes(
    quotes: list[QuoteResult],
    errors: list[str] | None,
    include_sources: bool = False,
) -> list[str]:
    ai_groups: dict[str, list[str]] = {}
    downgrade_notes: list[str] = []
    for q in quotes:
        if q.ai_resolved_from:
            label = format_label(q.display_name, q.market, q.contract_type)
            ai_groups.setdefault(q.ai_resolved_from, []).append(label)
        if q.downgraded_to_perp:
            downgrade_notes.append(q.display_name)

    notes: list[str] = []
    for orig, targets in ai_groups.items():
        if len(targets) == 1:
            notes.append(f"💡 AI识别: {orig} → {targets[0]}")
        else:
            notes.append(f"💡 AI识别「{orig}」→ {', '.join(targets)}")
    if downgrade_notes:
        notes.append(f"ℹ️ 无现货，已自动切换合约: {', '.join(downgrade_notes)}")
    if include_sources:
        src_footer = _format_source_footer(quotes)
        if src_footer:
            notes.append(src_footer)
    if errors:
        notes.append(f"⚠️ 未获取到行情: {', '.join(errors)}")
    return notes


def _pick_heading_emoji(quotes: list[QuoteResult]) -> str:
    if not quotes:
        return "📊"
    avg = sum(q.change_pct for q in quotes) / len(quotes)
    if avg > 0:
        return "📈"
    if avg < 0:
        return "📉"
    return "📊"


def format_quote_list(
    quotes: list[QuoteResult],
    color_style: str = "cn",
    errors: list[str] | None = None,
    show_source: bool = True,
    output_format: str = "plain",
    title: str = "",
    icon_style: str = "circle",
) -> str:
    if output_format == "markdown_table":
        notes = _collect_notes(quotes, errors, include_sources=show_source)
        heading = f"### {_pick_heading_emoji(quotes)} {title.strip() or '实时行情'}"
        rows = [
            heading,
            "",
            "| 标的 | 价格 | 涨跌 |",
            "| :--- | ---: | ---: |",
        ]
        for q in quotes:
            label = _escape_md_cell(format_label(q.display_name, q.market, q.contract_type))
            price_str = _escape_md_cell(format_price(q.price, q.currency))
            change_str = _escape_md_cell(
                format_change(q.change_pct, color_style=color_style, icon_style=icon_style)
            )
            rows.append(f"| **{label}** | {price_str} | {change_str} |")
        if notes:
            rows.append("")
            rows.extend(f"> {note}" for note in notes)
        return "\n".join(rows)

    if output_format == "markdown_list":
        notes = _collect_notes(quotes, errors, include_sources=show_source)
        heading = f"### {_pick_heading_emoji(quotes)} {title.strip() or '实时行情'}"
        rows = [heading, ""]
        for q in quotes:
            label = format_label(q.display_name, q.market, q.contract_type)
            price_str = format_price(q.price, q.currency)
            change_str = format_change(
                q.change_pct,
                color_style=color_style,
                icon_style=icon_style,
            )
            rows.append(f"- **{label}** {price_str} ({change_str})")
        if notes:
            rows.append("")
            rows.extend(f"> {note}" for note in notes)
        return "\n".join(rows)

    notes = _collect_notes(quotes, errors, include_sources=show_source)
    lines: list[str] = []
    if title.strip():
        lines.append(f"{_pick_heading_emoji(quotes)} {title.strip()}")
        lines.append(_PLAIN_DIVIDER)
    lines.extend(
        format_quote_line(
            q,
            color_style=color_style,
            show_source=False,
            icon_style=icon_style,
        )
        for q in quotes
    )
    if notes:
        lines.append(_PLAIN_DIVIDER)
        lines.extend(notes)
    return "\n".join(lines)


def format_volume(volume: float) -> str:
    """Format USD volume concisely (e.g. $6.8K, $1.2M)."""
    if volume >= 1_000_000:
        return f"${volume / 1_000_000:.1f}M"
    if volume >= 1_000:
        return f"${volume / 1_000:.1f}K"
    if volume > 0:
        return f"${volume:.0f}"
    return ""


def _format_prob_bar(probability: float, width: int = 10) -> str:
    """Render a compact Unicode progress bar for a percentage in [0, 100]."""
    pct = max(0.0, min(100.0, probability))
    filled = round((pct / 100.0) * width)
    return "█" * filled + "░" * (width - filled)


def format_polymarket_events(
    events: list[PolymarketEvent],
    output_format: str = "plain",
    translated: bool = True,
) -> str:
    """Format Polymarket prediction market events for plain text or markdown."""
    if output_format in ("markdown_table", "markdown_list"):
        rows = ["### 🔮 Polymarket 预测市场", ""]
        for ev in events:
            display_title = _escape_md_cell(ev.translated_title or ev.title)
            status = "已结算" if ev.closed else "进行中"
            rows.append(f"**{display_title}** [{status}]")
            for o in ev.outcomes:
                bar = _format_prob_bar(o.probability)
                rows.append(f"- {_escape_md_cell(o.label)}: `{bar}` **{o.probability:.1f}%**")
            vol_str = format_volume(ev.volume)
            if vol_str:
                rows.append(f"- 成交量: {vol_str}")
            rows.append("")
        rows.append("> 📡 来源: Polymarket")
        if not translated:
            rows.append("> 💡 配置 LLM Provider 可自动中译英检索并翻译盘口")
        return "\n".join(rows)

    lines = ["🔮 Polymarket 预测市场", _PLAIN_DIVIDER]
    for idx, ev in enumerate(events):
        if idx > 0:
            lines.append("")
        display_title = ev.translated_title or ev.title
        status_text = "已结算" if ev.closed else "进行中"
        lines.append(f"📌 {display_title}")
        for o in ev.outcomes:
            bar = _format_prob_bar(o.probability)
            lines.append(f"• {o.label}  {bar} {o.probability:.1f}%")
        vol_str = format_volume(ev.volume)
        if vol_str:
            lines.append(f"成交量 {vol_str} · {status_text}")
        else:
            lines.append(status_text)
    lines.append(_PLAIN_DIVIDER)
    lines.append("📡 来源: Polymarket")
    if not translated:
        lines.append("💡 配置 LLM Provider 可自动中译英检索并翻译盘口")
    return "\n".join(lines)


def _format_return_multiplier(probability: float) -> str:
    """Return implied decimal payout multiplier string (e.g. '1.40x') for probability >= 0.5%."""
    if probability < 0.5:
        return ""
    mult = 100.0 / probability
    return f"{mult:.2f}x" if mult < 10 else f"{mult:.1f}x"


def format_polymarket_forward_nodes(
    events: list[PolymarketEvent],
    query: str = "",
    translated: bool = True,
) -> list[str]:
    """Build per-node text blocks for sending Polymarket results as forward chat history."""
    header_lines = ["🔮 Polymarket 预测市场汇总"]
    if query.strip():
        header_lines.append(f"检索词：{query.strip()}")
    header_lines.append(f"共 {len(events)} 个相关盘口 · 📡 来源: Polymarket")
    if not translated:
        header_lines.append("💡 配置 LLM Provider 可自动中译英检索并翻译盘口")

    blocks = ["\n".join(header_lines)]
    for ev in events:
        display_title = ev.translated_title or ev.title
        status_text = "已结算" if ev.closed else "进行中"
        ev_lines = [f"📌 {display_title}"]
        for o in ev.outcomes:
            bar = _format_prob_bar(o.probability)
            ret_str = "" if ev.closed else _format_return_multiplier(o.probability)
            if ret_str:
                ev_lines.append(f"• {o.label}  {bar} {o.probability:.1f}%（回报 {ret_str}）")
            else:
                ev_lines.append(f"• {o.label}  {bar} {o.probability:.1f}%")
        vol_str = format_volume(ev.volume)
        if vol_str:
            ev_lines.append(f"成交量 {vol_str} · {status_text}")
        else:
            ev_lines.append(status_text)
        blocks.append("\n".join(ev_lines))
    return blocks
