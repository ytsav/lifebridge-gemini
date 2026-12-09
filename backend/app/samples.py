from __future__ import annotations

import base64
import io
from pathlib import Path
from typing import Any
from PIL import Image, ImageDraw, ImageFont

from .models import SourceItem

SAMPLES_DIR = Path(__file__).resolve().parents[1] / "samples"


def _load_font(size: int, bold: bool = False):
    candidates = (
        [
            "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        ]
        if bold
        else [
            "/System/Library/Fonts/Supplemental/Arial.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        ]
    )
    for path in candidates:
        try:
            return ImageFont.truetype(path, size)
        except Exception:
            continue
    return ImageFont.load_default()


def _render_doc_png(
    header_title: str,
    subheader: str,
    lines: list[tuple[str, str]],
    accent_rgb: tuple[int, int, int] = (30, 64, 175),
    smudge_line_index: int | None = None,
) -> str:
    """Render a crisp, realistic medical slip/lab PNG in memory and return base64 data URL."""
    w, h = 820, 620
    img = Image.new("RGB", (w, h), (250, 249, 244))
    draw = ImageDraw.Draw(img)

    # Subtle paper border & header bar
    draw.rectangle([16, 16, w - 16, h - 16], outline=(203, 213, 225), width=2)
    draw.rectangle([16, 16, w - 16, 98], fill=accent_rgb)

    f_title = _load_font(24, bold=True)
    f_sub = _load_font(15, bold=False)
    f_label = _load_font(17, bold=True)
    f_body = _load_font(19, bold=False)

    draw.text((36, 30), header_title, fill=(255, 255, 255), font=f_title)
    draw.text((36, 64), subheader, fill=(226, 232, 240), font=f_sub)

    y = 124
    for idx, (tag, text) in enumerate(lines):
        draw.line([(36, y - 6), (w - 36, y - 6)], fill=(226, 232, 240), width=1)
        if tag:
            draw.text((38, y + 4), tag, fill=(71, 85, 105), font=f_label)
            draw.text((220, y + 2), text, fill=(15, 23, 42), font=f_body)
        else:
            draw.text((38, y + 2), text, fill=(15, 23, 42), font=f_body)

        # Optional ink smudge over an ambiguous dose so Gemini genuinely sees it as unclear
        if smudge_line_index is not None and idx == smudge_line_index:
            draw.rectangle([335, y + 2, 412, y + 28], fill=(148, 163, 184))
            draw.line([(338, y + 14), (408, y + 12)], fill=(71, 85, 105), width=3)
            draw.text((342, y + 4), "4?/8?", fill=(51, 65, 85), font=f_sub)

        y += 58

    draw.text(
        (36, h - 46),
        "Synthetic Demo Document — LifeBridge Verification Sample",
        fill=(148, 163, 184),
        font=f_sub,
    )

    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/png;base64,{b64}"


def get_sample_list() -> list[dict[str, Any]]:
    return [
        {
            "id": "real_handwritten_opd",
            "title": "Real handwritten hospital OPD slip (image only)",
            "domain": "medical",
            "description": "Real messy handwritten oncology OPD slip — Gemini reads the handwriting live with zero hardcoded text, flags unclear items, and turns room numbers, tests & dates into a clear checklist.",
            "source_count": 1,
        },
        {
            "id": "medical_reconciliation",
            "title": "Medical Stack (Conflicts + Smudged Dose)",
            "domain": "medical",
            "description": "Discharge Rx photo + Lab/Old Rx photo + Caregiver note. Triggers live NIH RxNorm, OpenFDA, lab threshold check, and Human Verification Gate.",
            "source_count": 3,
        },
        {
            "id": "crisis_warroom",
            "title": "Flood Crisis SOS (Duplicates + Live Weather)",
            "domain": "crisis",
            "description": "3 chaotic WhatsApp forwards (2 duplicates + 1 vague rumor) + live Chennai weather & nearby hospitals via Open-Meteo & OpenStreetMap.",
            "source_count": 3,
        },
        {
            "id": "clean_medical",
            "title": "Clean Prescription (Proof-or-Silence Control)",
            "domain": "medical",
            "description": "Safe, clear prescription with zero conflicts. Proves LifeBridge stays calm and does not invent fake warnings.",
            "source_count": 1,
        },
    ]


def build_sample_payload(sample_id: str) -> dict[str, Any]:
    if sample_id == "real_handwritten_opd":
        img_path = SAMPLES_DIR / "real_opd_slip.jpg"
        b64 = base64.b64encode(img_path.read_bytes()).decode("ascii")
        return {
            "id": sample_id,
            "city_hint": None,
            "sources": [
                SourceItem(
                    id="S1",
                    title="Hospital_OPD_Slip.jpg",
                    kind="image",
                    mime_type="image/jpeg",
                    data_base64=f"data:image/jpeg;base64,{b64}",
                    enabled=True,
                ).model_dump(),
            ],
        }

    if sample_id == "medical_reconciliation":
        s1_img = _render_doc_png(
            header_title="CITY CARE HOSPITAL — DISCHARGE PRESCRIPTION",
            subheader="Patient: R. Sharma (68M)  |  Date: 09 Dec 2026  |  Ward: General Medicine",
            lines=[
                ("Rx 1:", "Tab. Ecosprin 75 mg — 1 tab Morning after breakfast"),
                ("Rx 2:", "Tab. Glycomet 500 mg — 1 tab Morning & Night after meals"),
                ("Rx 3:", "Tab. Augmentin 625 mg — 1 tab Twice Daily x 5 days"),
                ("Rx 4:", "Tab. Telma [SMUDGED] mg — 1 tab Morning (dose blurred)"),
                ("Notes:", "Follow up in OPD after 7 days with kidney panel."),
            ],
            accent_rgb=(15, 118, 110),
            smudge_line_index=3,
        )
        s2_img = _render_doc_png(
            header_title="DIAGNOSTIC LAB & PRIOR CARDIOLOGY SLIP",
            subheader="Patient: R. Sharma (68M)  |  Lab Date: 08 Dec 2026",
            lines=[
                ("Prior Rx:", "Tab. Loprin 75 mg — 1 tab Daily (Cardiology Clinic)"),
                ("eGFR:", "26 mL/min/1.73m2  (LOW — Stage 4 Renal Impairment)"),
                ("Creatinine:", "2.8 mg/dL  (Reference: 0.6 - 1.3 mg/dL)"),
                ("Potassium:", "5.7 mEq/L  (HIGH — Reference: 3.5 - 5.0 mEq/L)"),
                ("Hemoglobin:", "11.8 g/dL"),
            ],
            accent_rgb=(30, 58, 138),
        )
        return {
            "id": sample_id,
            "city_hint": None,
            "sources": [
                SourceItem(
                    id="S1",
                    title="Discharge_Prescription.png",
                    kind="image",
                    mime_type="image/png",
                    data_base64=s1_img,
                    enabled=True,
                ).model_dump(),
                SourceItem(
                    id="S2",
                    title="Lab_Report_and_Old_Rx.png",
                    kind="image",
                    mime_type="image/png",
                    data_base64=s2_img,
                    enabled=True,
                ).model_dump(),
                SourceItem(
                    id="S3",
                    title="Caregiver_Voice_Note_Transcript.txt",
                    kind="text",
                    mime_type="text/plain",
                    content_text=(
                        "Caregiver note (spoken): Papa has a known Penicillin allergy from 2019 — "
                        "he got a severe rash last time. He is still taking his old Loprin morning strip "
                        "along with the new hospital bag. Please check if all of these are safe together."
                    ),
                    enabled=True,
                ).model_dump(),
            ],
        }

    if sample_id == "crisis_warroom":
        return {
            "id": sample_id,
            "city_hint": "Chennai, India",
            "sources": [
                SourceItem(
                    id="S1",
                    title="WhatsApp_SOS_Group_A.txt",
                    kind="text",
                    mime_type="text/plain",
                    content_text=(
                        "URGENT HELP NEEDED!! 3 elderly people including 1 dialysis patient stranded on "
                        "1st floor near Velachery Bus Stand, Chennai. Ground floor flooded 4 feet, heavy rain. "
                        "Contact Rajesh: 9840123456. Battery 9%."
                    ),
                    enabled=True,
                ).model_dump(),
                SourceItem(
                    id="S2",
                    title="WhatsApp_Forward_Duplicate.txt",
                    kind="text",
                    mime_type="text/plain",
                    content_text=(
                        "Pls forward!! Dialysis uncle + 2 seniors stuck near Velachery Bus Stand Chennai, "
                        "water entering ground floor. Call +91 98401 23456 immediately!"
                    ),
                    enabled=True,
                ).model_dump(),
                SourceItem(
                    id="S3",
                    title="Unverified_Rumor_Forward.txt",
                    kind="text",
                    mime_type="text/plain",
                    content_text=(
                        "FORWARDED MANY TIMES: Chembarambakkam dam gate broke just now! Whole south side "
                        "under 10ft water! Send boats everywhere ASAP!!"
                    ),
                    enabled=True,
                ).model_dump(),
            ],
        }

    # clean_medical (Negative Control)
    clean_img = _render_doc_png(
        header_title="OUTPATIENT CLINIC — FOLLOW-UP PRESCRIPTION",
        subheader="Patient: A. Verma (45F)  |  Date: 09 Dec 2026  |  Allergies: None Known",
        lines=[
            ("Rx 1:", "Tab. Atorva 10 mg (Atorvastatin) — 1 tab at Night after dinner"),
            ("Rx 2:", "Tab. Pan 40 mg (Pantoprazole) — 1 tab Morning before breakfast"),
            ("Lab Check:", "HbA1c: 5.6% (Normal)  |  eGFR: 88 mL/min/1.73m2 (Normal)"),
            ("Advice:", "Brisk walk 30 mins daily. Review in 3 months."),
        ],
        accent_rgb=(21, 128, 61),
    )
    return {
        "id": sample_id,
        "city_hint": None,
        "sources": [
            SourceItem(
                id="S1",
                title="Clean_Followup_Prescription.png",
                kind="image",
                mime_type="image/png",
                data_base64=clean_img,
                enabled=True,
            ).model_dump(),
        ],
    }
