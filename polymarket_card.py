from __future__ import annotations

import html

from .formatter import format_volume
from .models import PolymarketEvent


def _bar_color(probability: float) -> str:
    if probability >= 50.0:
        return "#22c55e"
    if probability >= 20.0:
        return "#38bdf8"
    return "#94a3b8"


def render_polymarket_card_html(
    events: list[PolymarketEvent],
    query: str = "",
    translated: bool = True,
) -> str:
    """Render a self-contained HTML card displaying Polymarket probabilities."""
    cards_html: list[str] = []
    for ev in events:
        primary_title = ev.translated_title or ev.title
        escaped_title = html.escape(primary_title)
        status_badge = (
            '<span class="badge-closed">已结算</span>'
            if ev.closed
            else '<span class="badge-live">进行中</span>'
        )
        vol_str = format_volume(ev.volume)
        vol_badge = (
            f'<span class="badge-vol">成交量 {html.escape(vol_str)}</span>'
            if vol_str
            else ""
        )

        subtitle_html = ""
        if ev.translated_title and ev.translated_title.strip() != ev.title.strip():
            subtitle_html = f'<div class="event-subtitle">{html.escape(ev.title)}</div>'

        outcomes_html: list[str] = []
        for outcome in ev.outcomes:
            pct = max(0.0, min(100.0, outcome.probability))
            color = _bar_color(pct)
            outcomes_html.append(
                f"""
                <div class="outcome-row">
                  <div class="outcome-head">
                    <span class="outcome-label">{html.escape(outcome.label)}</span>
                    <span class="outcome-pct" style="color:{color};">{pct:.1f}%</span>
                  </div>
                  <div class="bar-track">
                    <div class="bar-fill" style="width:{pct:.1f}%;background:{color};"></div>
                  </div>
                </div>
                """
            )

        cards_html.append(
            f"""
            <div class="event-card">
              <div class="event-header">
                <div class="event-title">{escaped_title}</div>
                <div class="event-badges">{status_badge}{vol_badge}</div>
              </div>
              {subtitle_html}
              <div class="outcomes">{''.join(outcomes_html)}</div>
            </div>
            """
        )

    query_html = (
        f'<div class="header-query">检索词：{html.escape(query.strip())}</div>'
        if query.strip()
        else ""
    )
    footer_note = (
        ""
        if translated
        else '<div class="footer-hint">提示：配置 LLM Provider 后可自动中译英检索并翻译盘口</div>'
    )

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<style>
  * {{
    box-sizing: border-box;
    margin: 0;
    padding: 0;
  }}
  html, body {{
    width: 100%;
    background: #0b1120;
  }}
  body {{
    color: #e2e8f0;
    font-family: "PingFang SC", "Microsoft YaHei", "Noto Sans CJK SC", "Segoe UI", sans-serif;
    padding: 24px 28px;
  }}
  .header {{
    display: flex;
    justify-content: space-between;
    align-items: flex-end;
    margin-bottom: 16px;
    padding-bottom: 12px;
    border-bottom: 1px solid #1e293b;
  }}
  .header-title {{
    font-size: 22px;
    font-weight: 700;
    color: #f8fafc;
    letter-spacing: 0.3px;
  }}
  .header-query {{
    font-size: 13px;
    color: #94a3b8;
    max-width: 45%;
    text-align: right;
    word-break: break-word;
  }}
  .event-card {{
    background: #131c31;
    border: 1px solid #24324d;
    border-radius: 14px;
    padding: 16px 18px;
    margin-bottom: 14px;
  }}
  .event-header {{
    display: flex;
    justify-content: space-between;
    align-items: flex-start;
    gap: 12px;
  }}
  .event-title {{
    font-size: 17px;
    font-weight: 700;
    color: #f1f5f9;
    line-height: 1.4;
    flex: 1;
  }}
  .event-badges {{
    display: flex;
    gap: 6px;
    flex-shrink: 0;
    align-items: center;
  }}
  .badge-live, .badge-closed, .badge-vol {{
    font-size: 11px;
    padding: 3px 8px;
    border-radius: 999px;
    font-weight: 600;
    white-space: nowrap;
  }}
  .badge-live {{
    background: rgba(34, 197, 94, 0.16);
    color: #4ade80;
    border: 1px solid rgba(34, 197, 94, 0.3);
  }}
  .badge-closed {{
    background: rgba(148, 163, 184, 0.16);
    color: #cbd5e1;
    border: 1px solid rgba(148, 163, 184, 0.3);
  }}
  .badge-vol {{
    background: rgba(56, 189, 248, 0.12);
    color: #7dd3fc;
    border: 1px solid rgba(56, 189, 248, 0.25);
  }}
  .event-subtitle {{
    margin-top: 4px;
    font-size: 12px;
    color: #64748b;
    line-height: 1.35;
  }}
  .outcomes {{
    margin-top: 14px;
    display: flex;
    flex-direction: column;
    gap: 10px;
  }}
  .outcome-head {{
    display: flex;
    justify-content: space-between;
    align-items: baseline;
    margin-bottom: 5px;
    gap: 10px;
  }}
  .outcome-label {{
    font-size: 14px;
    color: #cbd5e1;
    line-height: 1.35;
    word-break: break-word;
  }}
  .outcome-pct {{
    font-size: 15px;
    font-weight: 700;
    font-variant-numeric: tabular-nums;
    flex-shrink: 0;
  }}
  .bar-track {{
    width: 100%;
    height: 8px;
    background: #1e293b;
    border-radius: 999px;
    overflow: hidden;
  }}
  .bar-fill {{
    height: 100%;
    border-radius: 999px;
  }}
  .footer {{
    margin-top: 6px;
    font-size: 12px;
    color: #64748b;
    display: flex;
    justify-content: space-between;
    align-items: center;
  }}
  .footer-hint {{
    margin-top: 6px;
    font-size: 12px;
    color: #94a3b8;
  }}
</style>
</head>
<body>
  <div class="header">
    <div class="header-title">🔮 Polymarket 预测市场</div>
    {query_html}
  </div>
  {''.join(cards_html)}
  <div class="footer">
    <span>📡 数据来源: Polymarket</span>
    <span>实时隐含概率</span>
  </div>
  {footer_note}
</body>
</html>"""
