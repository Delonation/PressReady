"""AI image super-resolution for print PDFs.

Finds raster images that are too low-resolution for the intended print size and
replaces them in-place with AI-upscaled versions, writing a new PDF that is
ready to send to print.

The AI backend uses Real-ESRGAN weights loaded through `spandrel` (torch). Those
dependencies are heavy and optional — install them with:

    pip install -r requirements-upscale.txt

If the AI backend is unavailable, the tool falls back to high-quality Lanczos
resampling so it still produces an upscaled PDF (lower quality, but no GPU or
model download required).

Command-line usage:

    python -m preflight.upscale input.pdf output.pdf --width 130 --height 180
"""

import io
import os
import sys
import argparse
import urllib.request

import fitz  # PyMuPDF

# Default Real-ESRGAN x4 model. Downloaded on first use and cached locally.
MODEL_URL = (
    "https://github.com/xinntao/Real-ESRGAN/releases/download/"
    "v0.1.0/RealESRGAN_x4plus.pth"
)
MODEL_SCALE = 4
DEFAULT_TARGET_PPI = 300
CACHE_DIR = os.path.join(os.path.expanduser("~"), ".cache", "pdf-preflight")

# Tile size (px) for AI inference so large images don't exhaust memory.
_TILE = 256
_TILE_PAD = 16

MM_PER_INCH = 25.4
POINTS_PER_INCH = 72

# Lazily-initialised (model, device); populated on first AI upscale.
_MODEL_CACHE = None


# ---------------------------------------------------------------------------
# AI backend (optional)
# ---------------------------------------------------------------------------

def ai_available():
    """Return True if torch + spandrel are importable."""
    try:
        import torch  # noqa: F401
        import spandrel  # noqa: F401
        return True
    except ImportError:
        return False


def _download_weights(dest):
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    print(f"⬇️  Downloading Real-ESRGAN weights (~64 MB) to {dest} ...")
    urllib.request.urlretrieve(MODEL_URL, dest)
    print("✅ Weights downloaded.")


def _ensure_weights():
    dest = os.path.join(CACHE_DIR, os.path.basename(MODEL_URL))
    if not os.path.exists(dest):
        _download_weights(dest)
    return dest


def _load_model():
    """Load the Real-ESRGAN model once and cache it with its torch device."""
    global _MODEL_CACHE
    if _MODEL_CACHE is not None:
        return _MODEL_CACHE

    import torch
    from spandrel import ModelLoader

    weights = _ensure_weights()
    model = ModelLoader().load_from_file(weights).eval()

    if torch.cuda.is_available():
        device = "cuda"
    elif getattr(torch.backends, "mps", None) and torch.backends.mps.is_available():
        device = "mps"
    else:
        device = "cpu"

    model.to(device)
    _MODEL_CACHE = (model, device)
    return _MODEL_CACHE


def _ai_upscale(pil_img):
    """Upscale a PIL RGB image by MODEL_SCALE using tiled Real-ESRGAN inference."""
    import numpy as np
    import torch
    from PIL import Image

    model, device = _load_model()
    rgb = pil_img.convert("RGB")
    src = np.asarray(rgb).astype("float32") / 255.0  # H,W,3
    h, w, _ = src.shape

    out = np.zeros((h * MODEL_SCALE, w * MODEL_SCALE, 3), dtype="float32")

    with torch.no_grad():
        for y in range(0, h, _TILE):
            for x in range(0, w, _TILE):
                # Tile bounds with padding to avoid seams.
                x0, y0 = max(x - _TILE_PAD, 0), max(y - _TILE_PAD, 0)
                x1, y1 = min(x + _TILE + _TILE_PAD, w), min(y + _TILE + _TILE_PAD, h)
                tile = src[y0:y1, x0:x1, :]

                t = torch.from_numpy(tile).permute(2, 0, 1).unsqueeze(0).to(device)
                up = model(t).clamp(0, 1).squeeze(0).permute(1, 2, 0).cpu().numpy()

                # Crop the padding back out and place into the output canvas.
                cx0, cy0 = (x - x0) * MODEL_SCALE, (y - y0) * MODEL_SCALE
                tx1 = min(x + _TILE, w)
                ty1 = min(y + _TILE, h)
                cw, ch = (tx1 - x) * MODEL_SCALE, (ty1 - y) * MODEL_SCALE
                out[y * MODEL_SCALE:ty1 * MODEL_SCALE,
                    x * MODEL_SCALE:tx1 * MODEL_SCALE, :] = up[cy0:cy0 + ch, cx0:cx0 + cw, :]

    arr = (out * 255.0).round().clip(0, 255).astype("uint8")
    return Image.fromarray(arr, mode="RGB")


# ---------------------------------------------------------------------------
# Fallback backend (always available with Pillow)
# ---------------------------------------------------------------------------

def _lanczos_upscale(pil_img, scale):
    from PIL import Image

    w, h = pil_img.size
    return pil_img.resize((round(w * scale), round(h * scale)), Image.LANCZOS)


# ---------------------------------------------------------------------------
# Core: upscale one PIL image to a target linear scale
# ---------------------------------------------------------------------------

def upscale_image(pil_img, target_scale, backend="auto"):
    """Return ``pil_img`` enlarged by ``target_scale`` (linear).

    ``backend`` is ``"ai"``, ``"lanczos"`` or ``"auto"`` (AI when available).
    The AI model has a fixed x4 factor, so the result is run through the model
    as many times as needed and then Lanczos-resized to the exact target size.
    """
    from PIL import Image

    use_ai = backend == "ai" or (backend == "auto" and ai_available())

    if not use_ai:
        return _lanczos_upscale(pil_img, target_scale)

    result = pil_img
    achieved = 1.0
    while achieved < target_scale:
        result = _ai_upscale(result)
        achieved *= MODEL_SCALE

    # Resize down to the exact target (achieved is always >= target here).
    final_w = round(pil_img.width * target_scale)
    final_h = round(pil_img.height * target_scale)
    if (result.width, result.height) != (final_w, final_h):
        result = result.resize((final_w, final_h), Image.LANCZOS)
    return result


# ---------------------------------------------------------------------------
# PDF pipeline
# ---------------------------------------------------------------------------

def _replace_image_in_place(doc, xref, pil_img, original_mode):
    """Rewrite image ``xref`` with ``pil_img``'s pixels, in place.

    Uses raw Flate-compressed samples so no new xref is created (PyMuPDF's
    ``replace_image`` leaves a duplicate copy behind). CMYK sources are kept as
    DeviceCMYK so the result isn't later flagged as RGB; RGB otherwise.

    Note: colour is written as Device{RGB,CMYK} — any original ICC profile is
    dropped, so treat CMYK output as a best-effort approximation.
    """
    import zlib

    if original_mode == "CMYK":
        out = pil_img.convert("CMYK")
        colorspace, ncomp = "/DeviceCMYK", 4
    else:
        out = pil_img.convert("RGB")
        colorspace, ncomp = "/DeviceRGB", 3

    raw = out.tobytes()  # uncompressed, interleaved samples
    doc.update_stream(xref, zlib.compress(raw), compress=False)

    doc.xref_set_key(xref, "Width", str(out.width))
    doc.xref_set_key(xref, "Height", str(out.height))
    doc.xref_set_key(xref, "BitsPerComponent", "8")
    doc.xref_set_key(xref, "ColorSpace", colorspace)
    doc.xref_set_key(xref, "Filter", "/FlateDecode")
    # Drop keys that no longer apply to the rewritten raw stream.
    for key in ("DecodeParms", "SMask", "Decode"):
        if doc.xref_get_key(xref, key)[0] != "null":
            doc.xref_set_key(xref, key, "null")


def _effective_ppi(img_px, disp_pts, print_scale):
    """Effective print resolution of one image dimension.

    ``img_px``: pixels along the axis. ``disp_pts``: displayed size on the PDF
    page in points. ``print_scale``: intended_size / pdf_size for that axis.
    """
    disp_inches = (disp_pts / POINTS_PER_INCH) * print_scale
    if disp_inches <= 0:
        return None
    return img_px / disp_inches


def upscale_pdf(in_path, out_path, user_w_mm=None, user_h_mm=None,
                target_ppi=DEFAULT_TARGET_PPI, threshold_ppi=None, backend="auto"):
    """Upscale every under-resolution image in ``in_path`` and save ``out_path``.

    Images whose effective PPI (at the intended print size) is below
    ``threshold_ppi`` (default: ``target_ppi``) are enlarged so they reach
    ``target_ppi``. Returns a summary dict with a per-image log.

    ``user_w_mm`` / ``user_h_mm`` are the intended real-world print size. Leave
    them as ``None`` to treat the PDF at its own size (scale 1:1) — i.e. bring
    every image up to ``target_ppi`` at the page's current physical dimensions.
    """
    from PIL import Image

    if threshold_ppi is None:
        threshold_ppi = target_ppi

    backend_used = "ai" if (backend == "ai" or (backend == "auto" and ai_available())) else "lanczos"
    log = []
    upscaled_count = 0

    doc = fitz.open(in_path)
    try:
        for pno, page in enumerate(doc, start=1):
            # Print scale for this page: intended mm / page mm.
            rect = page.rect
            pdf_w_mm = rect.width / POINTS_PER_INCH * MM_PER_INCH
            pdf_h_mm = rect.height / POINTS_PER_INCH * MM_PER_INCH
            scale_x = (user_w_mm / pdf_w_mm) if (user_w_mm and pdf_w_mm) else 1.0
            scale_y = (user_h_mm / pdf_h_mm) if (user_h_mm and pdf_h_mm) else 1.0

            for img in page.get_images(full=True):
                xref = img[0]
                rects = page.get_image_rects(xref)
                if not rects:
                    continue
                disp = max(rects, key=lambda r: r.width * r.height)

                base = doc.extract_image(xref)
                try:
                    pil_img = Image.open(io.BytesIO(base["image"]))
                    pil_img.load()
                except Exception as exc:
                    log.append(f"Page {pno} xref {xref}: skipped (decode failed: {exc})")
                    continue

                ppi_x = _effective_ppi(pil_img.width, disp.width, scale_x)
                ppi_y = _effective_ppi(pil_img.height, disp.height, scale_y)
                if not ppi_x or not ppi_y:
                    continue
                cur_ppi = min(ppi_x, ppi_y)

                if cur_ppi >= threshold_ppi:
                    log.append(f"Page {pno} xref {xref}: OK ({cur_ppi:.0f} PPI) — left as-is")
                    continue

                scale = target_ppi / cur_ppi
                new = upscale_image(pil_img, scale, backend=backend)
                _replace_image_in_place(doc, xref, new, pil_img.mode)
                upscaled_count += 1
                log.append(
                    f"Page {pno} xref {xref}: {cur_ppi:.0f} → ~{target_ppi} PPI "
                    f"({pil_img.width}x{pil_img.height} → {new.width}x{new.height}, {backend_used})"
                )

        doc.save(out_path, garbage=4, deflate=True)
    finally:
        doc.close()

    return {
        "input": in_path,
        "output": out_path,
        "backend": backend_used,
        "images_upscaled": upscaled_count,
        "log": log,
    }


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main(argv=None):
    parser = argparse.ArgumentParser(
        description="AI-upscale low-resolution images in a print PDF."
    )
    parser.add_argument("input", help="Input PDF path")
    parser.add_argument("output", help="Output PDF path")
    parser.add_argument("--width", type=float, default=None,
                        help="Intended print width in mm (omit to use the PDF's own size)")
    parser.add_argument("--height", type=float, default=None,
                        help="Intended print height in mm (omit to use the PDF's own size)")
    parser.add_argument("--target-ppi", type=int, default=DEFAULT_TARGET_PPI,
                        help=f"Target resolution (default {DEFAULT_TARGET_PPI})")
    parser.add_argument("--backend", choices=["auto", "ai", "lanczos"], default="auto",
                        help="Upscaling backend (default: auto)")
    args = parser.parse_args(argv)

    if args.backend != "lanczos" and not ai_available():
        print("⚠️  AI backend not installed (torch/spandrel). "
              "Falling back to Lanczos. Install requirements-upscale.txt for AI.",
              file=sys.stderr)

    result = upscale_pdf(
        args.input, args.output, args.width, args.height,
        target_ppi=args.target_ppi, backend=args.backend,
    )

    print(f"\nBackend: {result['backend']}")
    print(f"Images upscaled: {result['images_upscaled']}")
    for line in result["log"]:
        print(f"  • {line}")
    print(f"\n✅ Saved: {result['output']}")


if __name__ == "__main__":
    main()
