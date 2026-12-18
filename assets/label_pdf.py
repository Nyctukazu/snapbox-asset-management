"""Exact A4 (6x6, 30mm x 40mm) Figma QR label vector PDF generator.

Matches Figma node 115:1811 (SnapBox-Packaging / QR Code Design):
- Label card: 30mm x 40mm (3cm x 4cm), white background, full continuous
  #FF8800 rounded outer border (1.6mm radius) around all four sides.
- Inner QR box: 25mm x 25mm centered near top, #FF8800 0.40mm rounded border.
- QR code: ISO/IEC 18004 Error Correction Level H (30%), >= 4-module white quiet
  zone on all four sides, drawn as crisp vector rectangles (resolution-independent).
- Bottom code text: bold centered label code (e.g. MNL-00001) in black.
- Sheet geometry: ISO A4 (210mm x 297mm), 6 columns x 6 rows = 36 labels/page,
  /ViewerPreferences << /PrintScaling /None >> so printers keep 100% actual size.
"""

from dataclasses import dataclass
import math
import zlib

import segno

MM_TO_PT = 72.0 / 25.4

# ISO A4 page dimensions (exact)
A4_WIDTH_MM = 210.0
A4_HEIGHT_MM = 297.0
A4_WIDTH_PT = A4_WIDTH_MM * MM_TO_PT    # 595.2756 pt
A4_HEIGHT_PT = A4_HEIGHT_MM * MM_TO_PT  # 841.8898 pt

# 6x6 grid of 30mm x 40mm labels (36 labels per page)
GRID_COLS = 6
GRID_ROWS = 6
LABELS_PER_PAGE = GRID_COLS * GRID_ROWS  # 36
LABEL_WIDTH_MM = 30.0
LABEL_HEIGHT_MM = 40.0
COL_GAP_MM = 3.0
ROW_GAP_MM = 4.0
MARGIN_X_MM = (A4_WIDTH_MM - (GRID_COLS * LABEL_WIDTH_MM) - ((GRID_COLS - 1) * COL_GAP_MM)) / 2.0  # 7.5mm
MARGIN_Y_MM = (A4_HEIGHT_MM - (GRID_ROWS * LABEL_HEIGHT_MM) - ((GRID_ROWS - 1) * ROW_GAP_MM)) / 2.0  # 18.5mm

# Figma node 115:1811 exact proportional geometry (150px x 200px -> 30mm x 40mm; 1px = 0.2mm)
ORANGE_RGB = (1.0, 0.533333, 0.0)  # #FF8800 (#f80)
OUTER_RADIUS_MM = 1.6              # 8px * 0.2
OUTER_STROKE_MM = 0.30             # ~1px crisp hairline
INNER_BOX_SIZE_MM = 25.0           # 125px * 0.2 (83.33% of 30mm)
INNER_BOX_X_MM = (LABEL_WIDTH_MM - INNER_BOX_SIZE_MM) / 2.0  # 2.5mm
INNER_BOX_TOP_MM = 2.6             # 13px * 0.2
INNER_BOX_RADIUS_MM = 0.8          # 4px * 0.2
INNER_BOX_STROKE_MM = 0.40         # 2px * 0.2
QR_QUIET_MODULES = 4               # ISO/IEC 18004 minimum quiet zone

# Cubic Bezier constant for approximating a quarter circle: 4/3 * (sqrt(2) - 1)
_KAPPA = 0.5522847498

# Helvetica-Bold glyph advance widths (in 1/1000 em) for exact horizontal centering
_HELV_BOLD_WIDTHS = {
    " ": 278, "-": 333, ".": 278, "/": 278, ":": 333, "_": 556,
    "0": 556, "1": 556, "2": 556, "3": 556, "4": 556,
    "5": 556, "6": 556, "7": 556, "8": 556, "9": 556,
    "A": 722, "B": 722, "C": 722, "D": 722, "E": 667, "F": 611,
    "G": 778, "H": 722, "I": 278, "J": 556, "K": 722, "L": 611,
    "M": 833, "N": 722, "O": 778, "P": 667, "Q": 778, "R": 722,
    "S": 667, "T": 611, "U": 722, "V": 667, "W": 944, "X": 667,
    "Y": 667, "Z": 611,
}


@dataclass(frozen=True)
class PrintableLabel:
    code: str
    payload: str
    status: str = "unused"
    label_kind: str = "batch"


def _mm(value: float) -> float:
    return value * MM_TO_PT


def _pdf_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _estimate_text_width_pt(text: str, font_size_pt: float) -> float:
    total = sum(_HELV_BOLD_WIDTHS.get(ch.upper(), 600) for ch in text)
    return (total / 1000.0) * font_size_pt


def _rounded_rect_path(x: float, y: float, w: float, h: float, r: float) -> str:
    """Return PDF path operators for a rounded rectangle at bottom-left (x, y)."""
    r = min(r, w / 2.0, h / 2.0)
    k = r * _KAPPA
    x0, y0 = x, y
    x1, y1 = x + w, y + h
    return (
        f"{x0 + r:.3f} {y0:.3f} m "
        f"{x1 - r:.3f} {y0:.3f} l "
        f"{x1 - r + k:.3f} {y0:.3f} {x1:.3f} {y0 + r - k:.3f} {x1:.3f} {y0 + r:.3f} c "
        f"{x1:.3f} {y1 - r:.3f} l "
        f"{x1:.3f} {y1 - r + k:.3f} {x1 - r + k:.3f} {y1:.3f} {x1 - r:.3f} {y1:.3f} c "
        f"{x0 + r:.3f} {y1:.3f} l "
        f"{x0 + r - k:.3f} {y1:.3f} {x0:.3f} {y1 - r + k:.3f} {x0:.3f} {y1 - r:.3f} c "
        f"{x0:.3f} {y0 + r:.3f} l "
        f"{x0:.3f} {y0 + r - k:.3f} {x0 + r - k:.3f} {y0:.3f} {x0 + r:.3f} {y0:.3f} c h"
    )


def _draw_label_ops(label: PrintableLabel, *, origin_x_mm: float, origin_top_mm: float) -> list[str]:
    """Build vector PDF drawing instructions for one 30mm x 40mm Figma label."""
    ops: list[str] = ["q"]

    def pt_x(rel_x_mm: float) -> float:
        return _mm(origin_x_mm + rel_x_mm)

    def pt_y_bottom(rel_bottom_from_top_mm: float) -> float:
        return A4_HEIGHT_PT - _mm(origin_top_mm + rel_bottom_from_top_mm)

    lx = pt_x(0.0)
    ly = pt_y_bottom(LABEL_HEIGHT_MM)
    lw = _mm(LABEL_WIDTH_MM)
    lh = _mm(LABEL_HEIGHT_MM)
    r_outer = _mm(OUTER_RADIUS_MM)
    or_r, or_g, or_b = ORANGE_RGB

    # 1. Outer white card with full continuous #FF8800 rounded border (Figma 65:1810)
    ops.append(f"1 1 1 rg {or_r:.4f} {or_g:.4f} {or_b:.4f} RG {_mm(OUTER_STROKE_MM):.3f} w")
    ops.append(_rounded_rect_path(lx, ly, lw, lh, r_outer) + " B")

    # 2. Inner 25mm x 25mm #FF8800 rounded QR box (Figma 65:1813)
    ix = pt_x(INNER_BOX_X_MM)
    iy = pt_y_bottom(INNER_BOX_TOP_MM + INNER_BOX_SIZE_MM)
    iw = _mm(INNER_BOX_SIZE_MM)
    ih = _mm(INNER_BOX_SIZE_MM)
    ops.append(f"1 1 1 rg {or_r:.4f} {or_g:.4f} {or_b:.4f} RG {_mm(INNER_BOX_STROKE_MM):.3f} w")
    ops.append(_rounded_rect_path(ix, iy, iw, ih, _mm(INNER_BOX_RADIUS_MM)) + " B")

    # 4. Crisp vector QR code at Error Correction Level H with >= 4-module quiet zone (Figma 72:1826)
    qr = segno.make(label.payload, error="h")
    matrix = qr.matrix
    matrix_size = len(matrix)
    inner_clear_mm = INNER_BOX_SIZE_MM - (2.0 * INNER_BOX_STROKE_MM)
    module_mm = inner_clear_mm / (matrix_size + 2 * QR_QUIET_MODULES)
    qr_span_mm = module_mm * matrix_size
    qr_left_mm = INNER_BOX_X_MM + (INNER_BOX_SIZE_MM - qr_span_mm) / 2.0
    qr_top_mm = INNER_BOX_TOP_MM + (INNER_BOX_SIZE_MM - qr_span_mm) / 2.0

    mod_pt = _mm(module_mm)
    # Slight overlap (0.04pt) prevents hairline anti-aliasing seams between adjacent dark modules
    draw_mod_pt = mod_pt + 0.04
    ops.append("0 0 0 rg")
    for row_idx, row in enumerate(matrix):
        # Coalesce horizontal runs of dark modules for compact PDF stream size
        col_idx = 0
        while col_idx < matrix_size:
            if not row[col_idx]:
                col_idx += 1
                continue
            run_start = col_idx
            while col_idx < matrix_size and row[col_idx]:
                col_idx += 1
            run_len = col_idx - run_start
            rx = pt_x(qr_left_mm + run_start * module_mm)
            ry = pt_y_bottom(qr_top_mm + (row_idx + 1) * module_mm)
            rw = run_len * mod_pt + 0.04
            ops.append(f"{rx:.3f} {ry:.3f} {rw:.3f} {draw_mod_pt:.3f} re f")

    # 5. Bold centered bottom code text (Figma 71:1819: 16px*0.2 = 3.2mm -> ~9.2pt bold black)
    code_text = label.code.strip().upper()
    font_size_pt = 9.2
    max_text_w_pt = _mm(LABEL_WIDTH_MM - 5.0)
    est_w = _estimate_text_width_pt(code_text, font_size_pt)
    if est_w > max_text_w_pt and est_w > 0:
        font_size_pt = font_size_pt * (max_text_w_pt / est_w)
        est_w = _estimate_text_width_pt(code_text, font_size_pt)

    text_x = pt_x(LABEL_WIDTH_MM / 2.0) - (est_w / 2.0)
    # Center vertically inside the 30mm..40mm white bottom strip
    text_y = pt_y_bottom(35.0) - (font_size_pt * 0.34)
    ops.append(
        f"BT /F1 {font_size_pt:.2f} Tf 0 0 0 rg "
        f"{text_x:.3f} {text_y:.3f} Td ({_pdf_escape(code_text)}) Tj ET"
    )

    ops.append("Q")
    return ops


def paginate_labels(labels: list[PrintableLabel]) -> list[list[PrintableLabel]]:
    """Split printable labels into exact 36-per-page (6x6) A4 chunks."""
    if not labels:
        return []
    return [
        labels[offset : offset + LABELS_PER_PAGE]
        for offset in range(0, len(labels), LABELS_PER_PAGE)
    ]


def build_a4_labels_pdf(
    labels: list[PrintableLabel],
    *,
    title: str = "SnapBox QR Labels (A4 6x6)",
    compress: bool = True,
) -> bytes:
    """Render an exact A4 (210mm x 297mm) 6x6 vector PDF for the provided labels."""
    if not labels:
        raise ValueError("Cannot generate a PDF with zero labels.")

    pages = paginate_labels(labels)
    num_pages = len(pages)

    # Object numbering:
    # 1: Catalog (with /ViewerPreferences << /PrintScaling /None >>)
    # 2: Pages root
    # 3: Font (/Helvetica-Bold)
    # 4: Info dictionary
    # For each page i in 0..num_pages-1:
    #   page_obj_id = 5 + 2*i
    #   content_obj_id = 6 + 2*i
    objects: dict[int, bytes] = {}
    page_ids: list[int] = []

    for page_idx, page_labels in enumerate(pages):
        page_obj_id = 5 + 2 * page_idx
        content_obj_id = 6 + 2 * page_idx
        page_ids.append(page_obj_id)

        stream_ops: list[str] = []
        for slot_idx, item in enumerate(page_labels):
            row = slot_idx // GRID_COLS
            col = slot_idx % GRID_COLS
            origin_x_mm = MARGIN_X_MM + col * (LABEL_WIDTH_MM + COL_GAP_MM)
            origin_top_mm = MARGIN_Y_MM + row * (LABEL_HEIGHT_MM + ROW_GAP_MM)
            stream_ops.extend(
                _draw_label_ops(item, origin_x_mm=origin_x_mm, origin_top_mm=origin_top_mm)
            )

        raw_stream = ("\n".join(stream_ops) + "\n").encode("ascii")
        if compress:
            encoded_stream = zlib.compress(raw_stream)
            stream_dict = (
                f"<< /Length {len(encoded_stream)} /Filter /FlateDecode >>\n"
                f"stream\n"
            ).encode("ascii")
        else:
            encoded_stream = raw_stream
            stream_dict = f"<< /Length {len(encoded_stream)} >>\nstream\n".encode("ascii")

        objects[content_obj_id] = stream_dict + encoded_stream + b"\nendstream"
        objects[page_obj_id] = (
            f"<< /Type /Page /Parent 2 0 R "
            f"/MediaBox [0 0 {A4_WIDTH_PT:.3f} {A4_HEIGHT_PT:.3f}] "
            f"/Resources << /Font << /F1 3 0 R >> >> "
            f"/Contents {content_obj_id} 0 R >>"
        ).encode("ascii")

    kids_str = " ".join(f"{pid} 0 R" for pid in page_ids)
    objects[1] = (
        b"<< /Type /Catalog /Pages 2 0 R "
        b"/ViewerPreferences << /PrintScaling /None >> >>"
    )
    objects[2] = f"<< /Type /Pages /Kids [{kids_str}] /Count {num_pages} >>".encode("ascii")
    objects[3] = (
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>"
    )
    objects[4] = (
        f"<< /Title ({_pdf_escape(title)}) /Producer (SnapBox A4 Vector Label Generator) >>"
    ).encode("ascii")

    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    max_obj = max(objects.keys())
    offsets: list[int] = [0] * (max_obj + 1)

    for obj_id in range(1, max_obj + 1):
        offsets[obj_id] = len(out)
        out.extend(f"{obj_id} 0 obj\n".encode("ascii"))
        out.extend(objects[obj_id])
        out.extend(b"\nendobj\n")

    xref_offset = len(out)
    out.extend(f"xref\n0 {max_obj + 1}\n".encode("ascii"))
    out.extend(b"0000000000 65535 f \n")
    for obj_id in range(1, max_obj + 1):
        out.extend(f"{offsets[obj_id]:010d} 00000 n \n".encode("ascii"))

    out.extend(
        (
            f"trailer\n<< /Size {max_obj + 1} /Root 1 0 R /Info 4 0 R >>\n"
            f"startxref\n{xref_offset}\n%%EOF\n"
        ).encode("ascii")
    )
    return bytes(out)


def page_count_for_labels(count: int) -> int:
    return math.ceil(count / LABELS_PER_PAGE) if count > 0 else 0
