# PDF Preflight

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
pdf-preflight/
├── app.py                  # Flask web app (routes + upload handling)
├── preflight/              # Analysis engine (no Flask dependency)
│   ├── __init__.py         # exposes run_full_analysis()
│   ├── analysis.py         # low-level PDF inspection helpers
│   └── report.py           # combines checks into the flag report
├── templates/              # index (upload) + result (report) pages
├── static/                 # static assets
├── samples/                # example PDFs to try
├── uploads/                # runtime upload folder (git-ignored)
├── requirements.txt
└── LICENSE
```

The `preflight` package has no web dependencies, so the analysis can also be
used from a script or notebook:

```python
from preflight import run_full_analysis

print(run_full_analysis("samples/error_no-bleed_low-res_cmyk.pdf",
                        user_w_mm=130, user_h_mm=180))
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

Then open <http://127.0.0.1:5000>, drag in a PDF, enter its intended width and
height in millimetres, and click **Upload & Analyze**.

### Try the samples

- `samples/error_no-bleed_low-res_cmyk.pdf` — should raise red flags (no bleed,
  low resolution).
- `samples/ok_bleed_cmyk_high-res.pdf` — a cleaner file for comparison.

## Notes

- Uploaded files are stored in `uploads/` and cleared on each new upload; the
  folder is git-ignored.
- The upload size is capped at 50 MB (`MAX_CONTENT_LENGTH` in `app.py`).
- Tailwind is loaded from a CDN, so the UI needs an internet connection the
  first time it renders.

## License

MIT — see [LICENSE](LICENSE).
