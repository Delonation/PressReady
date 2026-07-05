# PressReady

A web tool that checks whether a print-ready PDF is actually production-ready.
Upload a PDF and the intended real-world size, and it returns a **red / orange
flag report** covering the issues that most often ruin a print job — missing
bleed, wrong scale, unembedded fonts, low-resolution images, and RGB colour in
a job that should be CMYK.

Built with Flask and a stack of PDF-inspection libraries (PyMuPDF, pikepdf,
pdfminer.six).

## What it checks

| Check | Flag | Meaning |
|-------|------|---------|
| No bleed, but artwork touches the page edge | 🔴 Red | Trimming will leave white slivers |
| Cropping / scale ratio doesn't match the intended size | 🔴 Red | The file can't be scaled to the real size cleanly |
| Wrong aspect ratio vs. the intended size | 🔴 Red | Final dimensions won't fit |
| Fonts used but not embedded | 🔴 Red | Fonts may be substituted on the printer's machine |
| Any image below 55 PPI at final size | 🔴 Red | Image will look blurry / pixelated in print |
| RGB colour instead of CMYK | 🟠 Orange | Colours may shift when converted for print |
| Fifth colour channel present (e.g. CutContour) | 🟠 Orange | A cut/spot path is defined — confirm it's intended |
| Live (non-outlined) fonts detected | 🟠 Orange | Converting text to curves avoids font issues |

**Red flags** should be fixed before printing; **orange flags** are
recommendations. The report also includes detailed per-page geometry (MediaBox
/ TrimBox / BleedBox), a font breakdown, document metadata, and an image
resolution summary.

## Project layout

```
pressready/
├── app.py                  # Flask web app (routes + upload handling)
├── preflight/              # Analysis engine (no Flask dependency)
│   ├── __init__.py         # exposes run_analysis() / run_full_analysis()
│   ├── analysis.py         # low-level PDF inspection helpers
│   ├── report.py           # combines checks into the flag report
│   └── upscale.py          # AI image super-resolution (optional deps)
├── templates/              # index (upload) + result (report) pages
├── static/                 # static assets
├── uploads/                # runtime upload folder (git-ignored)
├── pyproject.toml          # package metadata
├── requirements.txt        # core (validation) dependencies
├── requirements-upscale.txt # optional AI-upscaling dependencies
└── LICENSE
```

The `preflight` package has no web dependencies, so the analysis can also be
used from a script or notebook:

```python
from preflight import run_full_analysis

print(run_full_analysis("path/to/your.pdf", user_w_mm=130, user_h_mm=180))
```

## Getting started

Requires Python 3.9+.

```bash
# 1. Create and activate a virtual environment
python3 -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate

# 2. Install dependencies
pip install -r requirements.txt

# 3. Run the app
python app.py
```

Then open <http://127.0.0.1:8000>, drag in a PDF, and choose an action:

- **Run Preflight Check** — enter the intended width and height (mm) and get the
  red/orange flag report. From the results page you can then **Upscale this PDF**
  in one click.
- **Enhance images in PDF** — upscale the PDF's low-resolution images straight away
  (width/height optional; defaults to the PDF's own size), then download the
  result. Uses the AI backend if installed, otherwise Lanczos.

Change the port with `PORT=5001 python app.py` (default is `8000`, chosen
because macOS runs AirPlay Receiver on port 5000).

## AI image upscaling (optional)

Validation only *detects* low-resolution images. The `preflight/upscale.py`
module can also *fix* them: it finds every raster image whose effective
resolution is below the target (at the intended print size) and replaces it
in-place with an AI-upscaled version, writing a new print-ready PDF.

The AI backend runs **Real-ESRGAN** weights via
[`spandrel`](https://github.com/chaiNNer-org/spandrel) (PyTorch). These are
heavy and kept separate from the core install:

```bash
pip install -r requirements-upscale.txt
```

Then run it from the command line:

```bash
python -m preflight.upscale input.pdf output.pdf --width 130 --height 180
```

Options:

| Flag | Default | Meaning |
|------|---------|---------|
| `--width` / `--height` | (required) | Intended print size in mm |
| `--target-ppi` | `300` | Resolution to upscale under-res images to |
| `--backend` | `auto` | `ai` (Real-ESRGAN), `lanczos` (Pillow), or `auto` |

If the AI dependencies aren't installed, `auto` falls back to high-quality
**Lanczos** resampling so the command still works (lower quality, no model
download). The model weights (~64 MB) download automatically on first AI run and
are cached in `~/.cache/pressready/`.

**Known limitations:** colour is written as Device RGB/CMYK, so an original ICC
profile is dropped (CMYK output is a best-effort approximation). Upscaled files
are larger, since the images now carry real print-resolution pixel data.

## Notes

- Uploaded files are stored in `uploads/` and cleared on each new upload; the
  folder is git-ignored.
- The upload size is capped at 100 MB (`MAX_CONTENT_LENGTH` in `app.py`).
- Tailwind is loaded from a CDN, so the UI needs an internet connection the
  first time it renders.

## Author

Hammad Abid Hussain — GitHub [@Delonation](https://github.com/Delonation)

## License

MIT © 2025 Hammad Abid Hussain — see [LICENSE](LICENSE).
