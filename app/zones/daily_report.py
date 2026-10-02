"""Daily shift report generator and Telegram dispatcher for Numenor Vision.

Compiles zone presence analytics, workstation dwell time, break duration,
and safety violations for each daily shift (e.g. Day Shift 09:00 - 21:00).
Generates official A4 PDF documents in 3 languages (Uzbek, Russian, English)
with incident snapshot frames for Danger and Restricted zones, and dispatches
both an interactive HTML summary and all 3 PDF attachments to Telegram.
"""
from __future__ import annotations

import json
import logging
import os
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from app.zones.analytics import aggregate_zone_analytics

log = logging.getLogger("numenor.daily_report")
TZ_TASHKENT = ZoneInfo("Asia/Tashkent")


TRANSLATIONS: dict[str, dict[str, Any]] = {
    "uz": {
        "report_title": "NUMENOR VISION · ISHLAB CHIQARISH VA ISH O'RINLARI HISOBOTI",
        "report_subtitle": "Vision AI tizimi orqali shakllantirilgan kunlik smena tahlili",
        "date_label": "Sana",
        "shift_label": "Smena",
        "system_label": "Tizim",
        "system_val": "NUMENOR VISION (Vision AI Faol)",
        "gen_time_label": "Tuzilgan vaqt",
        "kpi_heading": "1. Asosiy Smena Ko'rsatkichlari (KPI)",
        "kpi_workstation": "Ish o'rnida bo'lish",
        "kpi_break": "Dam olish zonasi",
        "kpi_violations": "Xavfsizlik qoidabuzarliklari",
        "kpi_violations_sub": "Xavfli / taqiqlangan",
        "kpi_total_dwell": "Jami nazorat vaqti",
        "visits_suffix": "ta kirish",
        "sessions_suffix": "ta sessiya",
        "cases_suffix": "ta holat",
        "zones_heading": "2. Zonalar Bo'yicha Batafsil Ko'rsatkichlar",
        "col_zone": "Zona nomi",
        "col_type": "Turi",
        "col_cam": "Kamera",
        "col_dwell": "Jami vaqt",
        "col_visits": "Kirishlar",
        "col_avg_dwell": "O'rtacha vaqt",
        "types": {
            "workstation": "Ish o'rni",
            "break_area": "Dam olish",
            "restricted_area": "Taqiqlangan",
            "hazard": "Xavfli zona",
            "free_zone": "Erkin zona",
        },
        "violations_heading": "3. Xavfli va Cheklangan Zonalar Qoidabuzarliklari Kadrlari",
        "violations_subtitle": "Xavfsizlik qoidabuzarliklari va xavfli hududlarga kirish dalil fotosuratlari",
        "no_violations": "Ushbu smena davomida xavfli yoki cheklangan zonalarda qoidabuzarliklar qayd etilmadi.",
        "incident_zone": "Zona",
        "incident_cam": "Kamera",
        "incident_time": "Vaqt",
        "incident_dur": "Davomiyligi",
        "sec_suffix": "soniya",
        "caption_doc": "Kunlik rasmiy hisobot (PDF · O'zbekcha)",
        "dur_sec": "{s} soniya",
        "dur_min_sec": "{m} daqiqa {s} soniya",
        "dur_min": "{m} daqiqa",
        "dur_hour_min": "{h} soat {m} daqiqa",
    },
    "ru": {
        "report_title": "NUMENOR VISION · ОТЧЕТ ПО ПРОИЗВОДСТВУ И РАБОЧИМ МЕСТАМ",
        "report_subtitle": "Ежедневный сменный анализ на базе системы компьютерного зрения Vision AI",
        "date_label": "Дата",
        "shift_label": "Смена",
        "system_label": "Система",
        "system_val": "NUMENOR VISION (Vision AI Активен)",
        "gen_time_label": "Время формирования",
        "kpi_heading": "1. Ключевые показатели смены (KPI)",
        "kpi_workstation": "Присутствие на рабочем месте",
        "kpi_break": "Зона отдыха",
        "kpi_violations": "Нарушения безопасности",
        "kpi_violations_sub": "Опасная / закрытая зона",
        "kpi_total_dwell": "Общее время мониторинга",
        "visits_suffix": "входов",
        "sessions_suffix": "сессий",
        "cases_suffix": "случаев",
        "zones_heading": "2. Подробная статистика по зонам",
        "col_zone": "Название зоны",
        "col_type": "Тип",
        "col_cam": "Камера",
        "col_dwell": "Общее время",
        "col_visits": "Входы",
        "col_avg_dwell": "Среднее время",
        "types": {
            "workstation": "Рабочее место",
            "break_area": "Зона отдыха",
            "restricted_area": "Запретная зона",
            "hazard": "Опасная зона",
            "free_zone": "Свободная зона",
        },
        "violations_heading": "3. Кадры нарушений в опасных и закрытых зонах",
        "violations_subtitle": "Фотофиксация и доказательная база зафиксированных нарушений безопасности",
        "no_violations": "За время данной смены нарушений в опасных или закрытых зонах не зафиксировано.",
        "incident_zone": "Зона",
        "incident_cam": "Камера",
        "incident_time": "Время",
        "incident_dur": "Длительность",
        "sec_suffix": "сек",
        "caption_doc": "Официальный сменный отчет (PDF · Русский)",
        "dur_sec": "{s} сек",
        "dur_min_sec": "{m} мин {s} сек",
        "dur_min": "{m} мин",
        "dur_hour_min": "{h} ч {m} мин",
    },
    "en": {
        "report_title": "NUMENOR VISION · PRODUCTION & WORKSPACE SHIFT REPORT",
        "report_subtitle": "Daily shift analytics generated by Computer Vision AI System",
        "date_label": "Date",
        "shift_label": "Shift",
        "system_label": "System",
        "system_val": "NUMENOR VISION (Vision AI Active)",
        "gen_time_label": "Generated at",
        "kpi_heading": "1. Key Shift Performance Indicators (KPI)",
        "kpi_workstation": "Workstation Presence",
        "kpi_break": "Break Area",
        "kpi_violations": "Safety Violations",
        "kpi_violations_sub": "Hazard / restricted area",
        "kpi_total_dwell": "Total Monitored Time",
        "visits_suffix": "visits",
        "sessions_suffix": "sessions",
        "cases_suffix": "incidents",
        "zones_heading": "2. Detailed Zone Metrics",
        "col_zone": "Zone Name",
        "col_type": "Type",
        "col_cam": "Camera",
        "col_dwell": "Total Dwell",
        "col_visits": "Visits",
        "col_avg_dwell": "Avg Dwell",
        "types": {
            "workstation": "Workstation",
            "break_area": "Break Area",
            "restricted_area": "Restricted Area",
            "hazard": "Hazard Zone",
            "free_zone": "Free Zone",
        },
        "violations_heading": "3. Hazard & Restricted Zone Violation Incident Frames",
        "violations_subtitle": "Camera snapshot evidence of recorded safety violation events",
        "no_violations": "No safety or restricted zone violations recorded during this shift.",
        "incident_zone": "Zone",
        "incident_cam": "Camera",
        "incident_time": "Time",
        "incident_dur": "Duration",
        "sec_suffix": "sec",
        "caption_doc": "Official Daily Shift Report (PDF · English)",
        "dur_sec": "{s} sec",
        "dur_min_sec": "{m} min {s} sec",
        "dur_min": "{m} min",
        "dur_hour_min": "{h} hr {m} min",
    },
}


def fmt_dur_lang(seconds: float, lang: str = "uz") -> str:
    """Formats duration in natural text for the target language."""
    s = int(round(seconds or 0))
    t = TRANSLATIONS.get(lang, TRANSLATIONS["uz"])
    if s < 60:
        return t["dur_sec"].format(s=s)
    m, sec = divmod(s, 60)
    if m < 60:
        return t["dur_min_sec"].format(m=m, s=sec) if sec > 0 else t["dur_min"].format(m=m)
    h, m = divmod(m, 60)
    return t["dur_hour_min"].format(h=h, m=m)


def fmt_dur_short(seconds: float) -> str:
    s = int(round(seconds or 0))
    if s < 60:
        return f"{s}s"
    m, sec = divmod(s, 60)
    if m < 60:
        return f"{m}m {sec}s" if sec > 0 else f"{m}m"
    h, m = divmod(m, 60)
    return f"{h}h {m}m"


def build_daily_report_data(
    zone_store: Any,
    zone_set: Any,
    date_str: str | None = None,
    shift_name: str = "Day Shift",
) -> dict[str, Any]:
    """Compiles shift metrics and violations for the target date."""
    now_dt = datetime.now(TZ_TASHKENT)
    if date_str:
        try:
            target_dt = datetime.strptime(date_str, "%Y-%m-%d").replace(tzinfo=TZ_TASHKENT)
        except ValueError:
            target_dt = now_dt
    else:
        target_dt = now_dt

    date_formatted = target_dt.strftime("%Y-%m-%d")
    
    # Day shift bounds: 09:00:00 to 21:00:00 (or current time if today and earlier)
    start_of_shift = datetime(target_dt.year, target_dt.month, target_dt.day, 9, 0, 0, tzinfo=TZ_TASHKENT).timestamp()
    end_of_shift = datetime(target_dt.year, target_dt.month, target_dt.day, 21, 0, 0, tzinfo=TZ_TASHKENT).timestamp()
    
    now_ts = time.time()
    effective_end_ts = min(now_ts, end_of_shift)
    if effective_end_ts < start_of_shift:
        start_of_shift = datetime(target_dt.year, target_dt.month, target_dt.day, 0, 0, 0, tzinfo=TZ_TASHKENT).timestamp()

    analytics = aggregate_zone_analytics(
        zone_store=zone_store,
        zone_set=zone_set,
        from_ts=start_of_shift,
        to_ts=effective_end_ts,
    )

    summary = analytics.get("summary", {})
    ws = summary.get("workstation", {})
    brk = summary.get("break_area", {})
    rest = summary.get("restricted_area", {})
    haz = summary.get("hazard", {})
    violations = analytics.get("violations", [])

    return {
        "date_str": date_formatted,
        "shift_name": shift_name,
        "generated_at": now_dt.strftime("%Y-%m-%d %H:%M:%S"),
        "from_time": "09:00",
        "to_time": "21:00",
        "total_dwell_s": analytics.get("total_dwell_s", 0.0),
        "total_visits": analytics.get("total_visits", 0),
        "workstation": {
            "dwell_s": ws.get("dwell_s", 0.0),
            "visits": ws.get("visits", 0),
            "avg_dwell_s": ws.get("avg_dwell_s", 0.0),
        },
        "break_area": {
            "dwell_s": brk.get("dwell_s", 0.0),
            "visits": brk.get("visits", 0),
            "avg_dwell_s": brk.get("avg_dwell_s", 0.0),
        },
        "restricted_area": {
            "dwell_s": rest.get("dwell_s", 0.0),
            "visits": rest.get("visits", 0),
        },
        "hazard": {
            "dwell_s": haz.get("dwell_s", 0.0),
            "visits": haz.get("visits", 0),
        },
        "violation_count": len(violations),
        "zones": analytics.get("zones", []),
        "violations": violations,
    }


def format_telegram_report_text(data: dict[str, Any], public_url: str = "") -> dict[str, Any]:
    """Creates a formatted HTML message and inline keyboard for Telegram."""
    date_str = data["date_str"]
    shift_name = data["shift_name"]
    ws = data["workstation"]
    brk = data["break_area"]
    v_count = data["violation_count"]

    ws_text = f"<b>{fmt_dur_lang(ws['dwell_s'], 'uz')}</b> ({ws['visits']} ta kirish, o'rtacha {fmt_dur_short(ws['avg_dwell_s'])})"
    brk_text = f"<b>{fmt_dur_lang(brk['dwell_s'], 'uz')}</b> ({brk['visits']} ta kirish)"
    
    if v_count > 0:
        v_text = f"⚠️ <b>{v_count} ta qoidabuzarlik</b>"
    else:
        v_text = "✅ <b>Qoidabuzarliklar qayd etilmadi</b> (0)"

    zone_lines = []
    type_labels = TRANSLATIONS["uz"]["types"]
    for z in data.get("zones", []):
        z_type = type_labels.get(z.get("zone_type"), z.get("zone_type"))
        z_dwell = fmt_dur_short(z.get("dwell_s", 0.0))
        z_visits = z.get("visits", 0)
        ic = "🏢" if z.get("zone_type") == "workstation" else "☕" if z.get("zone_type") == "break_area" else "⚠️"
        zone_lines.append(f"{ic} <b>{z.get('zone_name')}</b> ({z_type}):\n   └ {z_dwell} · {z_visits} ta kirish")

    zones_block = "\n".join(zone_lines) if zone_lines else "<i>Zonalarda faollik qayd etilmadi</i>"

    text = (
        f"📊 <b>KUNLIK SMENA HISOBOTI · NUMENOR VISION</b>\n"
        f"🏢 <b>Smena:</b> {shift_name} (09:00 — 21:00)\n"
        f"📅 <b>Sana:</b> {date_str}\n"
        f"🕒 <b>Hisobot vaqti:</b> 21:00 (Asia/Tashkent)\n\n"
        f"━━━━━━━━━━━━━━━━━━━\n"
        f"📈 <b>ASOSIY SMENA KO'RSATKICHLARI:</b>\n"
        f"🧑‍💻 <b>Ish o'rnida bo'lish:</b> {ws_text}\n"
        f"☕ <b>Dam olish zonasi:</b> {brk_text}\n"
        f"🛡️ <b>Xavfsizlik:</b> {v_text}\n"
        f"⏱️ <b>Jami nazorat vaqti:</b> <b>{fmt_dur_lang(data['total_dwell_s'], 'uz')}</b> ({data['total_visits']} ta sessiya)\n\n"
        f"━━━━━━━━━━━━━━━━━━━\n"
        f"📍 <b>ZONALAR BO'YICHA TAQSIMOT:</b>\n"
        f"{zones_block}\n\n"
        f"<i>Hisobot Vision AI moduli orqali avtomatik tuzildi. Rasmiy PDF hujjatlari (3 ta tilda: UZ, RU, EN) ilova qilinmoqda.</i>"
    )

    keyboard = None
    if public_url and public_url.startswith("https://"):
        web_app_url = public_url.rstrip("/") + "/#/zones"
        keyboard = {
            "inline_keyboard": [
                [{"text": "📊 Numenor Vision ochish", "web_app": {"url": web_app_url}}]
            ]
        }

    return {"text": text, "reply_markup": keyboard}


_FONTS_REGISTERED = False

def _register_report_fonts() -> tuple[str, str]:
    """Registers DejaVuSans Unicode font for Cyrillic and Uzbek support."""
    global _FONTS_REGISTERED
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont

    regular_font = "Helvetica"
    bold_font = "Helvetica-Bold"

    candidate_pairs = [
        (
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        ),
        (
            "C:/Windows/Fonts/arial.ttf",
            "C:/Windows/Fonts/arialbd.ttf",
        ),
    ]

    for reg_path, bold_path in candidate_pairs:
        if Path(reg_path).exists() and Path(bold_path).exists():
            try:
                if not _FONTS_REGISTERED:
                    pdfmetrics.registerFont(TTFont("ReportFont", reg_path))
                    pdfmetrics.registerFont(TTFont("ReportFont-Bold", bold_path))
                    _FONTS_REGISTERED = True
                return "ReportFont", "ReportFont-Bold"
            except Exception as e:
                log.warning("Could not register font %s: %s", reg_path, e)

    return regular_font, bold_font


def generate_pdf_report(data: dict[str, Any], output_path: str, lang: str = "uz") -> str:
    """Generates an official A4 PDF report in the specified language (uz, ru, or en)."""
    from reportlab.lib.pagesizes import A4
    from reportlab.lib import colors
    from reportlab.lib.units import mm
    from reportlab.platypus import (
        SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, HRFlowable, Image as RLImage, KeepTogether
    )
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle

    font_reg, font_bold = _register_report_fonts()
    t = TRANSLATIONS.get(lang, TRANSLATIONS["uz"])

    Path(output_path).parent.mkdir(parents=True, exist_ok=True)
    doc = SimpleDocTemplate(
        output_path,
        pagesize=A4,
        leftMargin=14 * mm,
        rightMargin=14 * mm,
        topMargin=14 * mm,
        bottomMargin=14 * mm,
    )

    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "ReportTitle",
        parent=styles["Normal"],
        fontName=font_bold,
        fontSize=15,
        leading=19,
        textColor=colors.HexColor("#0f172a"),
    )
    subtitle_style = ParagraphStyle(
        "ReportSubtitle",
        parent=styles["Normal"],
        fontName=font_reg,
        fontSize=9.5,
        leading=13,
        textColor=colors.HexColor("#64748b"),
    )
    h2_style = ParagraphStyle(
        "ReportH2",
        parent=styles["Normal"],
        fontName=font_bold,
        fontSize=11.5,
        leading=15,
        textColor=colors.HexColor("#1e293b"),
        spaceBefore=7,
        spaceAfter=3,
    )
    cell_style = ParagraphStyle(
        "ReportCell",
        parent=styles["Normal"],
        fontName=font_reg,
        fontSize=8.5,
        leading=11,
        textColor=colors.HexColor("#1e293b"),
    )
    cell_bold = ParagraphStyle(
        "ReportCellBold",
        parent=styles["Normal"],
        fontName=font_bold,
        fontSize=8.5,
        leading=11,
        textColor=colors.HexColor("#0f172a"),
    )
    th_style = ParagraphStyle(
        "ReportTH",
        parent=styles["Normal"],
        fontName=font_bold,
        fontSize=8.5,
        leading=11,
        textColor=colors.HexColor("#ffffff"),
    )
    incident_cap_style = ParagraphStyle(
        "IncidentCap",
        parent=styles["Normal"],
        fontName=font_reg,
        fontSize=8,
        leading=10.5,
        textColor=colors.HexColor("#1e293b"),
    )

    elements = []

    # 1. Header (NUMENOR VISION)
    elements.append(Paragraph(t["report_title"], title_style))
    elements.append(Paragraph(t["report_subtitle"], subtitle_style))
    elements.append(Spacer(1, 3 * mm))
    elements.append(HRFlowable(width="100%", thickness=1.5, color=colors.HexColor("#2563eb"), spaceAfter=8))

    # 2. Meta Info Table
    meta_data = [
        [
            Paragraph(f"<b>{t['date_label']}:</b> " + data["date_str"], cell_style),
            Paragraph(f"<b>{t['shift_label']}:</b> " + data["shift_name"] + " (09:00 — 21:00)", cell_style),
        ],
        [
            Paragraph(f"<b>{t['system_label']}:</b> " + t["system_val"], cell_style),
            Paragraph(f"<b>{t['gen_time_label']}:</b> " + data["generated_at"], cell_style),
        ],
    ]
    meta_table = Table(meta_data, colWidths=[91 * mm, 91 * mm])
    meta_table.setStyle(TableStyle([
        ("FONTNAME", (0, 0), (-1, -1), font_reg),
        ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#f8fafc")),
        ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
        ("INNERGRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#e2e8f0")),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))
    elements.append(meta_table)
    elements.append(Spacer(1, 5 * mm))

    # 3. KPI Summary Cards
    ws = data["workstation"]
    brk = data["break_area"]
    v_cnt = data["violation_count"]

    elements.append(Paragraph(t["kpi_heading"], h2_style))
    kpi_data = [
        [
            Paragraph(f"<b>{t['kpi_workstation']}</b><br/>" + fmt_dur_lang(ws["dwell_s"], lang) + f"<br/><font color='#64748b'>{ws['visits']} {t['visits_suffix']}</font>", cell_style),
            Paragraph(f"<b>{t['kpi_break']}</b><br/>" + fmt_dur_lang(brk["dwell_s"], lang) + f"<br/><font color='#64748b'>{brk['visits']} {t['visits_suffix']}</font>", cell_style),
            Paragraph(f"<b>{t['kpi_violations']}</b><br/>" + f"{v_cnt} {t['cases_suffix']}" + f"<br/><font color='#64748b'>{t['kpi_violations_sub']}</font>", cell_style),
            Paragraph(f"<b>{t['kpi_total_dwell']}</b><br/>" + fmt_dur_lang(data["total_dwell_s"], lang) + f"<br/><font color='#64748b'>{data['total_visits']} {t['sessions_suffix']}</font>", cell_style),
        ]
    ]
    kpi_table = Table(kpi_data, colWidths=[45.5 * mm, 45.5 * mm, 45.5 * mm, 45.5 * mm])
    kpi_table.setStyle(TableStyle([
        ("FONTNAME", (0, 0), (-1, -1), font_reg),
        ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#f1f5f9")),
        ("BOX", (0, 0), (-1, -1), 1, colors.HexColor("#cbd5e1")),
        ("INNERGRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
        ("ALIGN", (0, 0), (-1, -1), "CENTER"),
        ("TOPPADDING", (0, 0), (-1, -1), 6),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
    ]))
    elements.append(kpi_table)
    elements.append(Spacer(1, 5 * mm))

    # 4. Detailed Zone Breakdown Table
    elements.append(Paragraph(t["zones_heading"], h2_style))
    zone_rows = [
        [
            Paragraph(t["col_zone"], th_style),
            Paragraph(t["col_type"], th_style),
            Paragraph(t["col_cam"], th_style),
            Paragraph(t["col_dwell"], th_style),
            Paragraph(t["col_visits"], th_style),
            Paragraph(t["col_avg_dwell"], th_style),
        ]
    ]

    for z in data.get("zones", []):
        z_type = t["types"].get(z.get("zone_type"), z.get("zone_type"))
        cams = ", ".join(z.get("cameras", [])) or "—"
        dwell = fmt_dur_short(z.get("dwell_s", 0.0))
        visits = str(z.get("visits", 0))
        avg_d = fmt_dur_short(z.get("avg_dwell_s", 0.0))
        zone_rows.append([
            Paragraph(z.get("zone_name", ""), cell_bold),
            Paragraph(z_type, cell_style),
            Paragraph(cams, cell_style),
            Paragraph(dwell, cell_style),
            Paragraph(visits, cell_style),
            Paragraph(avg_d, cell_style),
        ])

    zone_table = Table(zone_rows, colWidths=[46 * mm, 30 * mm, 26 * mm, 28 * mm, 22 * mm, 30 * mm])
    zone_table.setStyle(TableStyle([
        ("FONTNAME", (0, 0), (-1, 0), font_bold),
        ("FONTNAME", (0, 1), (-1, -1), font_reg),
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1e293b")),
        ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#e2e8f0")),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f8fafc")]),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))
    elements.append(zone_table)
    elements.append(Spacer(1, 6 * mm))

    # 5. Incident Frames (Danger & Restricted Zones) - "barchasini korsatish"
    elements.append(Paragraph(t["violations_heading"], h2_style))
    elements.append(Paragraph(t["violations_subtitle"], subtitle_style))
    elements.append(Spacer(1, 3 * mm))

    violations_with_images = []
    for v in data.get("violations", []):
        img_p = v.get("image_path")
        if not img_p:
            continue
        p = Path(img_p)
        if not p.is_absolute():
            if Path(f"/app/{img_p}").exists():
                p = Path(f"/app/{img_p}")
            elif Path(f"/media/egox/42/PHONEWATCH_DS/{img_p}").exists():
                p = Path(f"/media/egox/42/PHONEWATCH_DS/{img_p}")
            elif Path(img_p).exists():
                p = Path(img_p)
        if p.exists() and p.stat().st_size > 0:
            violations_with_images.append((v, str(p)))

    if not violations_with_images:
        elements.append(Paragraph(f"<i>{t['no_violations']}</i>", cell_style))
    else:
        incident_rows = []
        for i in range(0, len(violations_with_images), 2):
            pair = violations_with_images[i:i+2]
            row_cells = []
            for v, img_file in pair:
                try:
                    img = RLImage(img_file, width=88 * mm, height=49.5 * mm)
                    z_type_label = t["types"].get(v.get("zone_type"), v.get("zone_type"))
                    cap_text = (
                        f"<b>{t['incident_cam']}:</b> {v.get('camera')} · "
                        f"<b>{t['incident_time']}:</b> {v.get('start_time')}<br/>"
                        f"<b>{t['incident_zone']}:</b> {v.get('zone_name')} ({z_type_label})<br/>"
                        f"<b>{t['incident_dur']}:</b> {v.get('dwell_s')} {t['sec_suffix']}"
                    )
                    cap_p = Paragraph(cap_text, incident_cap_style)
                    card = Table([[img], [cap_p]], colWidths=[88 * mm])
                    card.setStyle(TableStyle([
                        ("FONTNAME", (0, 0), (-1, -1), font_reg),
                        ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#f8fafc")),
                        ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
                        ("TOPPADDING", (0, 0), (-1, -1), 3),
                        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                        ("LEFTPADDING", (0, 0), (-1, -1), 3),
                        ("RIGHTPADDING", (0, 0), (-1, -1), 3),
                    ]))
                    row_cells.append(card)
                except Exception as ex:
                    log.warning("Could not include image %s: %s", img_file, ex)
                    row_cells.append(Paragraph(f"<i>Kadr yuklanmadi: {ex}</i>", cell_style))

            if len(row_cells) == 1:
                row_cells.append("")
            incident_rows.append(row_cells)

        incidents_table = Table(incident_rows, colWidths=[91 * mm, 91 * mm])
        incidents_table.setStyle(TableStyle([
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("ALIGN", (0, 0), (-1, -1), "CENTER"),
            ("TOPPADDING", (0, 0), (-1, -1), 3),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ("LEFTPADDING", (0, 0), (-1, -1), 1),
            ("RIGHTPADDING", (0, 0), (-1, -1), 1),
        ]))
        elements.append(incidents_table)

    # NOTE: Mas'ullar va Tasdiqlash (Signatures block) has been removed per user request.

    doc.build(elements)
    log.info("Daily PDF report (%s) generated at %s", lang, output_path)
    return output_path


def generate_all_reports(data: dict[str, Any], output_dir: str = "data/reports") -> dict[str, str]:
    """Generates PDF reports in 3 languages: uz, ru, and en."""
    d = Path(output_dir)
    d.mkdir(parents=True, exist_ok=True)
    date_str = data["date_str"]
    paths = {}
    for lang in ("uz", "ru", "en"):
        out_file = str(d / f"Numenor_Vision_Report_{lang.upper()}_{date_str}.pdf")
        generate_pdf_report(data, out_file, lang=lang)
        paths[lang] = out_file
    return paths


def send_daily_report_to_telegram(
    token: str,
    chat_ids: list[str],
    report_data: dict[str, Any],
    public_url: str = "",
    pdf_paths: dict[str, str] | str | None = None,
) -> dict[str, Any]:
    """Sends the formatted HTML report and 3 language PDF attachments to all Telegram chat recipients."""
    if not token or not chat_ids:
        log.warning("Telegram token or chat_ids missing; skipping dispatch")
        return {"ok": False, "error": "Telegram not configured"}

    msg_payload = format_telegram_report_text(report_data, public_url=public_url)
    api_base = f"https://api.telegram.org/bot{token}"
    client = httpx.Client(timeout=httpx.Timeout(30.0, connect=10.0))

    sent_messages = 0
    sent_documents = 0
    errors = []

    # Normalize pdf_paths
    if isinstance(pdf_paths, str):
        pdf_dict: dict[str, str] = {"uz": pdf_paths}
    elif isinstance(pdf_paths, dict):
        pdf_dict = pdf_paths
    else:
        pdf_dict = generate_all_reports(report_data)

    date_str = report_data["date_str"]
    shift_name = report_data["shift_name"]

    for cid in chat_ids:
        # 1. Send HTML message
        try:
            data: dict[str, Any] = {
                "chat_id": cid,
                "text": msg_payload["text"],
                "parse_mode": "HTML",
            }
            if msg_payload.get("reply_markup"):
                data["reply_markup"] = json.dumps(msg_payload["reply_markup"])

            r = client.post(f"{api_base}/sendMessage", data=data)
            res = r.json()
            if res.get("ok"):
                sent_messages += 1
                log.info("Daily report message sent to chat %s", cid)
            else:
                err = res.get("description", "Unknown error")
                log.error("Failed to send message to %s: %s", cid, err)
                errors.append(f"msg({cid}): {err}")
        except Exception as e:
            log.exception("Exception sending report message to %s", cid)
            errors.append(f"msg({cid}): {e}")

        # 2. Send 3 PDF attachments (UZ, RU, EN)
        lang_order = [("uz", "O'zbekcha"), ("ru", "Русский"), ("en", "English")]
        for lang, lang_title in lang_order:
            p = pdf_dict.get(lang)
            if not p or not Path(p).exists():
                continue
            try:
                pdf_bytes = Path(p).read_bytes()
                filename = f"Numenor_Vision_Report_{lang.upper()}_{date_str}.pdf"
                caption_text = (
                    f"📎 <b>{TRANSLATIONS[lang]['caption_doc']}</b>\n"
                    f"📅 {TRANSLATIONS[lang]['date_label']}: {date_str} · "
                    f"🏢 {shift_name} · Numenor Vision"
                )
                files = {"document": (filename, pdf_bytes, "application/pdf")}
                doc_data = {"chat_id": cid, "caption": caption_text, "parse_mode": "HTML"}

                r = client.post(f"{api_base}/sendDocument", data=doc_data, files=files)
                res = r.json()
                if res.get("ok"):
                    sent_documents += 1
                    log.info("Daily report PDF (%s) sent to chat %s", lang, cid)
                else:
                    err = res.get("description", "Unknown error")
                    log.error("Failed to send PDF (%s) to %s: %s", lang, cid, err)
                    errors.append(f"doc_{lang}({cid}): {err}")
            except Exception as e:
                log.exception("Exception sending PDF (%s) to %s", lang, cid)
                errors.append(f"doc_{lang}({cid}): {e}")

    return {
        "ok": sent_messages > 0,
        "sent_messages": sent_messages,
        "sent_documents": sent_documents,
        "errors": errors,
    }
