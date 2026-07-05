"""Combine the low-level checks into a human-readable preflight report.

``run_full_analysis`` opens a PDF, runs every check in :mod:`preflight.analysis`,
raises red flags (must fix before printing) and orange flags (recommended), and
returns the whole thing as a formatted text report.
"""

import io
import math

import pikepdf

from .analysis import (
    safe_get_box,
    points_to_mm,
    get_dimensions_in_mm,
    calculate_scale,
    analyze_pdf_fonts,
    create_pdf_report,
    generate_image_ppi_report_with_user_scale,
    detect_cutcontour,
    PPI_THRESHOLD,
)


def run_full_analysis(pdf_path, user_w_mm=130, user_h_mm=180):
    """Run the full preflight and return the report as a string.

    ``user_w_mm`` / ``user_h_mm`` are the intended real-world print dimensions,
    used to derive the scale ratio and effective image resolution.
    """
    output = io.StringIO()

    # --- Geometry: read boxes and bleed from every page ---
    with pikepdf.Pdf.open(pdf_path) as pdf:
        for page in pdf.pages:
            media_box_pts = page.MediaBox
            trim_box_pts = safe_get_box(page, "TrimBox") or media_box_pts
            bleed_box_pts = safe_get_box(page, "BleedBox") or media_box_pts

            trim_box_mm = [points_to_mm(v) for v in trim_box_pts]
            bleed_box_mm = [points_to_mm(v) for v in bleed_box_pts]

            media_box_round = [round(points_to_mm(v), 2) for v in media_box_pts]
            trim_box_round = [round(v, 2) for v in trim_box_mm]
            bleed_box_round = [round(v, 2) for v in bleed_box_mm]

            media_w, media_h = get_dimensions_in_mm(media_box_pts)
            trim_w, trim_h = get_dimensions_in_mm(trim_box_pts)
            bleed_w, bleed_h = get_dimensions_in_mm(bleed_box_pts)

            left_bleed = round(trim_box_mm[0] - bleed_box_mm[0], 2)
            bottom_bleed = round(trim_box_mm[1] - bleed_box_mm[1], 2)
            right_bleed = round(bleed_box_mm[2] - trim_box_mm[2], 2)
            top_bleed = round(bleed_box_mm[3] - trim_box_mm[3], 2)
            has_bleed = any(s > 0 for s in (left_bleed, bottom_bleed, right_bleed, top_bleed))

            ratio_str, _scale_factor = calculate_scale(
                round(trim_w, 2), round(trim_h, 2), user_w_mm, user_h_mm, tolerance=0.01
            )

    # --- Document-level checks ---
    fonts_analysis = analyze_pdf_fonts(pdf_path)
    final_report = create_pdf_report(pdf_path)
    ppi_report = generate_image_ppi_report_with_user_scale(pdf_path, user_w_mm, user_h_mm)
    cutcontour_pages = detect_cutcontour(pdf_path)

    # --- Flag detection ---
    red_flags = []
    orange_flags = []

    # Red flags: must be fixed before printing.
    if not has_bleed:
        red_flags.append(
            "🔴 Bleed is not included (although at least one object touches the edge of the page)"
        )
    if ratio_str == "Mismatch":
        red_flags.append(
            "🔴 Cropping has been applied incorrectly - the ratio does not match the "
            "expected real-world scaling"
        )
    expected_ratio = user_w_mm / user_h_mm
    pdf_ratio = trim_w / trim_h
    if abs(expected_ratio - pdf_ratio) > 0.05:
        red_flags.append(
            "🔴 The wrong aspect ratio was created – final size cannot be scaled properly"
        )
    fonts_not_embedded = [
        f for f, v in fonts_analysis["pikepdf_resources"].items() if not v["embedded"]
    ]
    if fonts_not_embedded:
        red_flags.append(
            "🔴 Fonts were used but not embedded — this may cause substitution during printing"
        )

    low_ppi = False
    if ppi_report:
        for line in ppi_report.splitlines():
            if "PPI:" in line:
                parts = line.split("PPI:")[-1].strip().split()
                try:
                    if float(parts[0]) < PPI_THRESHOLD:
                        low_ppi = True
                        break
                except (ValueError, IndexError):
                    continue
    if low_ppi:
        red_flags.append(
            f"🔴 At least one image is below {PPI_THRESHOLD} PPI (too low resolution for print)"
        )

    # Orange flags: recommended fixes.
    if "RGB" in final_report["colors_detected"]:
        orange_flags.append("🟠 The color space contains RGB instead of CMYK")
    if cutcontour_pages:
        orange_flags.append(
            "🟠 PDF contains a fifth color channel (e.g., CutContour for cutting path)"
        )
    if fonts_analysis["pdfminer_fonts"]:
        orange_flags.append(
            "🟠 PDF contains fonts (we recommend converting all fonts to curves before printing)"
        )

    # --- Summary report ---
    output.write("\n\n==============================\n")
    output.write("📋 CLIENT VALIDATION REPORT\n")
    output.write("==============================\n")

    if red_flags:
        output.write("\n🚨 RED FLAGS:\n")
        for red in red_flags:
            output.write(f"{red}\n")
    else:
        output.write("\n✅ No RED flags detected.\n")

    if orange_flags:
        output.write("\n⚠️ ORANGE FLAGS:\n")
        for orange in orange_flags:
            output.write(f"{orange}\n")
    else:
        output.write("\n✅ No ORANGE flags detected.\n")

    # --- Detailed per-page geometry ---
    output.write("\n\n\n\n==============================\n")
    output.write("📋 Detailed PDF REPORT\n")
    output.write("==============================\n\n\n")
    with pikepdf.Pdf.open(pdf_path) as pdf:
        for i, _page in enumerate(pdf.pages, start=1):
            output.write(f"===================== 📄  Page {i} =====================\n")
            output.write(
                f"MediaBox: corners (mm): {media_box_round}, "
                f"size: {round(media_w, 2)} x {round(media_h, 2)}\n"
            )
            output.write(
                f"TrimBox:  corners (mm): {trim_box_round}, "
                f"size: {round(trim_w, 2)} x {round(trim_h, 2)}\n"
            )
            output.write(
                f"BleedBox: corners (mm): {bleed_box_round}, "
                f"size: {round(bleed_w, 2)} x {round(bleed_h, 2)}\n"
            )
            output.write("Bleed per side (mm):\n")
            output.write(f"  Left   : {left_bleed}\n")
            output.write(f"  Bottom : {bottom_bleed}\n")
            output.write(f"  Right  : {right_bleed}\n")
            output.write(f"  Top    : {top_bleed}\n")
            output.write(
                "\nConclusion: This page {} bleed.\n".format("HAS" if has_bleed else "has NO")
            )
            output.write(
                f"Media size: {math.floor(round(bleed_w, 2))} x {math.floor(round(bleed_h, 2))} mm\n"
            )
            output.write(
                f"Page size: {math.floor(round(trim_w, 2))} x {math.floor(round(trim_h, 2))} mm\n"
            )
            output.write(f"Object size: {user_w_mm} x {user_h_mm} mm\n")
            if ratio_str == "Mismatch":
                output.write("\nPDF width/height ratio doesn't match the user's real-world ratio.\n")
            elif ratio_str == "Invalid PDF dimension":
                output.write("\nPDF dimension is zero or invalid.\n")
            else:
                output.write(f"Scale : {ratio_str} \n")

    # --- Fonts ---
    for fn, info in fonts_analysis["pdfminer_fonts"].items():
        output.write("\n=== (Text-based) FONTS ===\n")
        for size_in_pts in info["sizes"]:
            output.write(f"Detected Font: {fn}\n")
            output.write(f" Font Size: {size_in_pts} pts\n")
        output.write(
            f" Clean Name: {info['clean_name']}\n Sizes: {info['sizes']}\n"
            f" Color Type: {info['color_spaces']}\n Color: {info['colors']}\n"
        )

    for k, v in fonts_analysis["pikepdf_resources"].items():
        output.write("\n=== (Resource Dictionary) FONTS ===\n")
        output.write(
            f"{k} -> BaseFont: {v['font_name']} (clean: {v['clean_name']}), "
            f"Embedded: {v['embedded']}, Subtype: {v['subtype']}\n"
        )

    # --- Document metadata ---
    output.write("\n\n==============================\n")
    output.write("📊 PDF REPORT\n")
    for k, v in final_report.items():
        output.write(f"  • {k.replace('_', ' ').title()}: {v}\n")

    # --- Image resolution ---
    output.write("\n\n==============================\n")
    output.write("🖥️ IMAGE RESOLUTION REPORT\n")
    output.write(ppi_report)
    if cutcontour_pages:
        output.write(f"\n\nCutContour found on page(s): {cutcontour_pages}\n")
    else:
        output.write("\n\nNo CutContour references detected.\n")

    output.write("\n==============================\n")
    return output.getvalue()
