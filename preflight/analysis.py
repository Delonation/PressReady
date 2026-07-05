"""Low-level PDF inspection helpers.

Each function reads a single aspect of a PDF (page boxes, fonts, image
resolution, colour space, cut-contour paths) and returns plain Python data.
The higher-level ``preflight.report`` module combines these into a validation
report. Nothing here prints or has side effects.
"""

import os
import math
from datetime import datetime

import fitz  # PyMuPDF
import pikepdf
from pdfminer.high_level import extract_pages
from pdfminer.layout import LAParams, LTTextContainer, LTTextLine, LTChar

POINTS_PER_INCH = 72
POINTS_TO_MM = 25.4 / POINTS_PER_INCH
MM_PER_INCH = 25.4

# Images below this effective resolution are too low to print cleanly.
PPI_THRESHOLD = 55


def points_to_mm(value):
    """Convert a single PDF point value (Decimal or float) to millimetres."""
    return float(value) * POINTS_TO_MM


def mm_to_points(mm):
    """Convert millimetres to PDF points."""
    return float(mm) / POINTS_TO_MM


def get_dimensions_in_mm(box):
    """Return ``(width_mm, height_mm)`` for a ``[left, bottom, right, top]`` box."""
    left, bottom, right, top = box
    w_mm = float(right - left) * POINTS_TO_MM
    h_mm = float(top - bottom) * POINTS_TO_MM
    return w_mm, h_mm


def get_dimensions_in_points(box):
    """Return ``(width_pts, height_pts)`` for a ``[left, bottom, right, top]`` box."""
    left, bottom, right, top = box
    return float(right - left), float(top - bottom)


def safe_get_box(page, box_name):
    """Return a named box (e.g. ``'TrimBox'``) from a pikepdf page, or ``None``."""
    try:
        return getattr(page, box_name)
    except AttributeError:
        return None


def interpret_color_space(color_tuple):
    """Map a pdfminer colour tuple to a colour-space name by its length."""
    if not color_tuple:
        return "Unknown"
    length = len(color_tuple)
    if length == 1:
        return "Grayscale"
    elif length == 3:
        return "RGB"
    elif length == 4:
        return "CMYK"
    return "Unknown"


def remove_subset_prefix(font_name):
    """Strip a font subset prefix, e.g. ``'ABCDEF+MyriadPro' -> 'MyriadPro'``."""
    if "+" in font_name:
        parts = font_name.split("+", 1)
        return parts[1] if len(parts) > 1 else font_name
    return font_name


# ---------------------------------------------------------------------------
# File & document metadata
# ---------------------------------------------------------------------------

def get_file_size_mb(pdf_path):
    """Return the file size in megabytes, rounded to 2 decimals."""
    return round(os.path.getsize(pdf_path) / (1024 * 1024), 2)


def get_pdf_metadata(pdf_path):
    """Read PDF version and document info (creator, producer, title, date)."""
    pdf_version = "Unknown"
    creator = producer = title = "Unknown"
    creation_date_str = "Unknown"

    with open(pdf_path, "rb") as f:
        first_line = f.readline().decode("utf-8", errors="ignore").strip()
        if first_line.startswith("%PDF-"):
            pdf_version = first_line.replace("%PDF-", "").strip()

    with pikepdf.Pdf.open(pdf_path) as pdf:
        md = pdf.docinfo
        creator = str(md.get("/Creator", "Unknown"))
        producer = str(md.get("/Producer", "Unknown"))
        title = str(md.get("/Title", "Unknown"))
        cdate = str(md.get("/CreationDate", "Unknown")).replace("D:", "")
        if cdate and cdate != "Unknown":
            try:
                dt = datetime.strptime(cdate[:14], "%Y%m%d%H%M%S")
                creation_date_str = dt.strftime("%Y-%m-%d %H:%M:%S")
            except Exception:
                creation_date_str = cdate

    return {
        "pdf_version": pdf_version,
        "creator": creator,
        "producer": producer,
        "title": title,
        "creation_date": creation_date_str,
    }


# ---------------------------------------------------------------------------
# Page geometry
# ---------------------------------------------------------------------------

def get_page_and_media_size(pdf_path):
    """Return per-page TrimBox and MediaBox sizes in mm (TrimBox falls back to
    MediaBox when absent)."""
    results = []
    with pikepdf.Pdf.open(pdf_path) as pdf:
        for i, page in enumerate(pdf.pages, start=1):
            media_box = page.MediaBox
            trim_box = page.get("/TrimBox", None)
            has_trim = trim_box is not None
            if not has_trim:
                trim_box = media_box

            media_w_mm, media_h_mm = get_dimensions_in_mm(media_box)
            trim_w_mm, trim_h_mm = get_dimensions_in_mm(trim_box)

            results.append({
                "page_index": i,
                "trimbox_w_mm": round(trim_w_mm, 2),
                "trimbox_h_mm": round(trim_h_mm, 2),
                "mediabox_w_mm": round(media_w_mm, 2),
                "mediabox_h_mm": round(media_h_mm, 2),
            })
    return results


def get_first_page_size_mm(pdf_path, use_trimbox=False):
    """Return the first page's size in mm as a sorted ``(short, long)`` tuple."""
    with pikepdf.Pdf.open(pdf_path) as pdf:
        page = pdf.pages[0]
        if use_trimbox:
            box = page.get("/TrimBox", None) or page.MediaBox
        else:
            box = page.MediaBox

        width_mm, height_mm = get_dimensions_in_mm(box)
        return tuple(sorted([width_mm, height_mm]))


def calculate_scale(pdf_w_mm, pdf_h_mm, user_w_mm, user_h_mm, tolerance=0.01):
    """Derive a ``1:N`` scale ratio between the PDF size and the intended
    real-world size.

    Returns ``(ratio_str, scale_factor)``. If the width and height scale
    factors disagree beyond ``tolerance`` the ratio is ``"Mismatch"``; a zero
    dimension yields ``"Invalid PDF dimension"``.
    """
    if pdf_w_mm == 0 or pdf_h_mm == 0:
        return ("Invalid PDF dimension", None)

    scale_factor_w = user_w_mm / pdf_w_mm
    scale_factor_h = user_h_mm / pdf_h_mm

    if abs(scale_factor_w - scale_factor_h) <= tolerance:
        scale_factor = (scale_factor_w + scale_factor_h) / 2.0
        ratio_str = f"1:{math.floor(round(scale_factor, 2))}"
        return (ratio_str, scale_factor)
    return ("Mismatch", None)


# ---------------------------------------------------------------------------
# Fonts
# ---------------------------------------------------------------------------

def analyze_pdf_fonts(pdf_path):
    """Analyse fonts two ways.

    ``pdfminer_fonts`` reports the text-level fonts actually drawn (with sizes,
    colours and colour spaces). ``pikepdf_resources`` reports the font
    resources declared per page and whether each is embedded.
    """
    pdfminer_fonts_info = {}

    # 1) Text-level fonts via pdfminer.
    for page_layout in extract_pages(pdf_path, laparams=LAParams()):
        for element in page_layout:
            if not isinstance(element, LTTextContainer):
                continue
            for text_line in element:
                if not isinstance(text_line, LTTextLine):
                    continue
                for char in text_line:
                    if not isinstance(char, LTChar):
                        continue
                    fontname = char.fontname
                    size = round(char.size, 2)
                    color = getattr(char.graphicstate, "ncolor", None)

                    if fontname not in pdfminer_fonts_info:
                        pdfminer_fonts_info[fontname] = {
                            "sizes": set(),
                            "colors": set(),
                            "color_spaces": set(),
                            "clean_name": remove_subset_prefix(fontname),
                        }
                    info = pdfminer_fonts_info[fontname]
                    info["sizes"].add(size)
                    info["colors"].add(color)
                    info["color_spaces"].add(interpret_color_space(color))

    # 2) Font resources and embedding via pikepdf.
    pikepdf_data = {}
    with pikepdf.Pdf.open(pdf_path) as pdf:
        for page_i, page in enumerate(pdf.pages, start=1):
            resources = page.get("/Resources", {})
            if "/Font" not in resources:
                continue

            for font_ref_name, font_obj_ref in resources["/Font"].items():
                try:
                    if isinstance(font_obj_ref, pikepdf.Reference):
                        font_obj = pdf.get_object(font_obj_ref)
                    else:
                        font_obj = font_obj_ref

                    descriptor = font_obj.get("/FontDescriptor", None)
                    embedded = any(
                        descriptor and ff in descriptor
                        for ff in ("/FontFile", "/FontFile2", "/FontFile3")
                    )

                    basefont_str = str(font_obj.get("/BaseFont", "UnknownFont")).lstrip("/")
                    subtype = str(font_obj.get("/Subtype", "UnknownSubtype")).lstrip("/")

                    pikepdf_data[f"Page{page_i}-{font_ref_name}"] = {
                        "embedded": embedded,
                        "font_name": basefont_str,
                        "subtype": subtype,
                        "clean_name": remove_subset_prefix(basefont_str),
                    }
                except pikepdf.PdfError:
                    continue
                except Exception:
                    continue

    return {
        "pdfminer_fonts": pdfminer_fonts_info,
        "pikepdf_resources": pikepdf_data,
    }


# ---------------------------------------------------------------------------
# Colours & images
# ---------------------------------------------------------------------------

def analyze_colors_and_fonts(pdf_path):
    """Return the set of text colour spaces and font names used in the text."""
    text_colors = set()
    fonts_info = set()

    for page_layout in extract_pages(pdf_path, laparams=LAParams()):
        for element in page_layout:
            if not isinstance(element, LTTextContainer):
                continue
            for text_line in element:
                if not isinstance(text_line, LTTextLine):
                    continue
                for char in text_line:
                    if not isinstance(char, LTChar):
                        continue
                    color = getattr(char.graphicstate, "ncolor", None)
                    if color is not None:
                        text_colors.add(interpret_color_space(color))
                    fonts_info.add(char.fontname)

    return {"text_colors": text_colors, "fonts": fonts_info}


def analyze_images_resolution(pdf_path):
    """Return per-image pixel dimensions, colour space and effective DPI.

    Effective DPI is derived from how large the image is placed on the page,
    not its intrinsic pixel count.
    """
    results = []
    doc = fitz.open(pdf_path)
    try:
        for pno, page in enumerate(doc, start=1):
            for img in page.get_images(full=True):
                xref = img[0]
                base_image = doc.extract_image(xref)
                pix = fitz.Pixmap(doc, xref)
                width_px, height_px = pix.width, pix.height
                cs = base_image.get("colorspace", "Unknown")

                display_width_pts = display_height_pts = None
                try:
                    for b in page.get_text("rawdict")["blocks"]:
                        if b["type"] == 1:  # image block
                            bbox = b["bbox"]
                            display_width_pts = bbox[2] - bbox[0]
                            display_height_pts = bbox[3] - bbox[1]
                            break
                except Exception:
                    pass

                dpi_x = dpi_y = None
                if display_width_pts and display_height_pts:
                    w_inch = display_width_pts / POINTS_PER_INCH
                    h_inch = display_height_pts / POINTS_PER_INCH
                    dpi_x = round(width_px / w_inch, 2) if w_inch else None
                    dpi_y = round(height_px / h_inch, 2) if h_inch else None

                results.append({
                    "page": pno,
                    "width_px": width_px,
                    "height_px": height_px,
                    "colorspace": cs,
                    "dpi_x": dpi_x,
                    "dpi_y": dpi_y,
                })
    finally:
        doc.close()
    return results


def generate_image_ppi_report_with_user_scale(pdf_path, user_w_mm, user_h_mm):
    """Build a text report of each image's effective PPI at the intended print
    size, flagging any image below :data:`PPI_THRESHOLD`."""
    doc = fitz.open(pdf_path)
    report_lines = []
    ppis = []
    red_flag_images = []

    try:
        for page_number, page in enumerate(doc, start=1):
            image_list = page.get_images(full=True)
            if not image_list:
                continue

            report_lines.append(f"\n======📄 Page {page_number}")
            for img_index, img in enumerate(image_list, start=1):
                xref = img[0]
                pix = fitz.Pixmap(doc, xref)
                width_px, height_px = pix.width, pix.height

                dpi_x = round(width_px / (user_w_mm / MM_PER_INCH), 2)
                dpi_y = round(height_px / (user_h_mm / MM_PER_INCH), 2)
                avg_ppi = round((dpi_x + dpi_y) / 2, 2)
                ppis.append(avg_ppi)

                if avg_ppi < PPI_THRESHOLD:
                    red_flag_images.append((page_number, img_index, avg_ppi))
                    ppi_label = f"❌ RED FLAG - Low PPI: {avg_ppi}"
                else:
                    ppi_label = f"PPI: {avg_ppi}"

                report_lines.append(
                    f"   • Image #{img_index}: {width_px}x{height_px}px → {ppi_label}"
                )
    finally:
        doc.close()

    summary = "\n====== 🖼️ IMAGE RESOLUTION SUMMARY ======\n"
    if ppis:
        summary += f"Images Found     : {len(ppis)}\n"
        summary += f"Minimum PPI      : {min(ppis)}\n"
        summary += f"Maximum PPI      : {max(ppis)}\n"
    else:
        summary += "No raster images with calculable DPI found.\n"

    if red_flag_images:
        summary += f"\n🚩 RED FLAGS (Low Resolution Images Below {PPI_THRESHOLD} PPI):\n"
        for page_num, img_idx, ppi in red_flag_images:
            summary += f"   → Page {page_num}, Image #{img_idx}: {ppi} PPI\n"
    else:
        summary += f"\n✅ All images meet the resolution requirement (≥ {PPI_THRESHOLD} PPI).\n"

    return "\n".join(report_lines) + "\n" + summary


# ---------------------------------------------------------------------------
# Aggregate report dictionary
# ---------------------------------------------------------------------------

def create_pdf_report(pdf_path):
    """Assemble a flat dictionary of document-level facts used by the report."""
    report = {}
    meta = get_pdf_metadata(pdf_path)
    page_sizes = get_page_and_media_size(pdf_path)
    color_font_info = analyze_colors_and_fonts(pdf_path)
    image_info = analyze_images_resolution(pdf_path)

    report["file_name"] = os.path.basename(pdf_path)
    report["file_size_mb"] = get_file_size_mb(pdf_path)
    report["pdf_version"] = meta["pdf_version"]
    report["pdf_creator"] = meta["creator"]
    report["pdf_producer"] = meta["producer"]
    report["pdf_designer"] = meta["title"]
    report["pdf_date"] = meta["creation_date"]
    report["pages"] = len(page_sizes)

    if page_sizes:
        pf = page_sizes[0]
        report["page_format_mm"] = f'{pf["trimbox_w_mm"]} x {pf["trimbox_h_mm"]}'
        report["media_format_mm"] = f'{pf["mediabox_w_mm"]} x {pf["mediabox_h_mm"]}'
    else:
        report["page_format_mm"] = "Unknown"
        report["media_format_mm"] = "Unknown"

    if image_info:
        valid_dpis = [
            (img["dpi_x"] + img["dpi_y"]) / 2
            for img in image_info
            if img["dpi_x"] and img["dpi_y"]
        ]
        if valid_dpis:
            report["resolution_inside_pdf"] = (
                f"Min {round(min(valid_dpis), 2)} ~ Max {round(max(valid_dpis), 2)} DPI"
            )
        else:
            report["resolution_inside_pdf"] = "No calculable image DPI"
    else:
        report["resolution_inside_pdf"] = "No images found"

    report["colors_detected"] = (
        ", ".join(sorted(color_font_info["text_colors"]))
        if color_font_info["text_colors"] else "None"
    )
    report["fonts_detected"] = (
        ", ".join(sorted(color_font_info["fonts"]))
        if color_font_info["fonts"]
        else "No text-based fonts found (maybe outlines)"
    )
    report["object_size_1to1_mm"] = "N/A (PDF doesn't store real-world scale)"

    return report


# ---------------------------------------------------------------------------
# CutContour (5th-channel / cut path) detection
# ---------------------------------------------------------------------------

def find_cutcontour_in_colorspace(pdf_path):
    """Find pages whose ColorSpace dictionary names a CutContour separation."""
    found_pages = []
    with pikepdf.Pdf.open(pdf_path) as pdf:
        for page_number, page in enumerate(pdf.pages, start=1):
            resources = page.get("/Resources", {})
            if "/ColorSpace" not in resources:
                continue
            for cs_name, cs_value in resources["/ColorSpace"].items():
                key_str, val_str = str(cs_name), str(cs_value)
                if any("CutContur" in s or "CutContour" in s for s in (key_str, val_str)):
                    found_pages.append(page_number)
                    break
    return list(set(found_pages))


def search_cutcontour_in_contents(pdf_path):
    """Find pages whose raw content stream references a CutContour."""
    found_pages = []
    with pikepdf.Pdf.open(pdf_path) as pdf:
        for page_number, page in enumerate(pdf.pages, start=1):
            content_data = ""
            contents = page.get("/Contents")
            if contents is None:
                continue
            streams = contents if isinstance(contents, pikepdf.Array) else [contents]
            for c in streams:
                try:
                    stream_obj = c.get_object() if hasattr(c, "get_object") else c
                    content_data += stream_obj.read_bytes().decode("latin1", errors="ignore")
                except Exception:
                    pass
            if "CutContur" in content_data or "CutContour" in content_data:
                found_pages.append(page_number)
    return list(set(found_pages))


def search_cutcontour_in_drawings(pdf_path):
    """Find pages with a CutContour-named or bright-magenta stroked drawing."""
    found_pages = []
    doc = fitz.open(pdf_path)
    try:
        for page_number, page in enumerate(doc, start=1):
            for drawing in page.get_drawings():
                if "CutContur" in str(drawing) or "CutContour" in str(drawing):
                    found_pages.append(page_number)
                    break
                stroke = drawing.get("stroke")
                if stroke:
                    r, g, b = stroke
                    if r > 0.9 and g < 0.2 and b > 0.9:  # near-pure magenta
                        found_pages.append(page_number)
                        break
    finally:
        doc.close()
    return list(set(found_pages))


def detect_cutcontour(pdf_path):
    """Combine all detection strategies; return sorted page numbers with a cut path."""
    all_pages = set(
        find_cutcontour_in_colorspace(pdf_path)
        + search_cutcontour_in_contents(pdf_path)
        + search_cutcontour_in_drawings(pdf_path)
    )
    return sorted(all_pages)
