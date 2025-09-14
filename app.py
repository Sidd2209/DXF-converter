"""
Simple DXF → DXF 2004 (AC1018) converter using Flask and ezdxf.

How to run locally (beginner-friendly):
1) Install dependencies in your Python environment:
   pip install Flask ezdxf

2) From this project folder, run with Flask (recommended):
   export FLASK_APP=app.py
   export FLASK_ENV=development  # optional, enables auto-reload
   flask run

   Or run directly with Python:
   python app.py

Open http://127.0.0.1:5000 in your browser.

Notes:
- Uploaded files are saved to the `uploads/` folder temporarily.
- Converted files are saved to the `converted/` folder and deleted after download.
- SPLINE entities in model space are approximated to LWPOLYLINE using flattening.
"""

import os
from datetime import datetime
from pathlib import Path
from typing import Iterable, Tuple

from flask import (
    Flask,
    flash,
    redirect,
    render_template,
    request,
    send_from_directory,
    url_for,
)
from werkzeug.utils import secure_filename

import ezdxf
from ezdxf.entities import Spline
from ezdxf.lldxf.const import DXFError
from ezdxf.document import Drawing


BASE_DIR = Path(__file__).resolve().parent
UPLOAD_DIR = BASE_DIR / "uploads"
CONVERTED_DIR = BASE_DIR / "converted"


app = Flask(__name__)
app.secret_key = "change-this-secret-in-production"  # needed for flash messages

# Basic config
app.config["MAX_CONTENT_LENGTH"] = 32 * 1024 * 1024  # 32 MB upload limit
app.config["ALLOWED_EXTENSIONS"] = {"dxf"}

# Ensure folders exist at startup
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
CONVERTED_DIR.mkdir(parents=True, exist_ok=True)


def allowed_file(filename: str) -> bool:
    """Return True if filename has an allowed extension (DXF)."""
    return "." in filename and filename.rsplit(".", 1)[1].lower() in app.config["ALLOWED_EXTENSIONS"]


def flatten_splines_to_lwpolylines(doc: Drawing) -> None:
    """Approximate SPLINE entities in model space to LWPOLYLINE.

    - Uses Spline.flattening() to generate approximation points.
    - Copies a few common DXF attributes (layer, color, linetype) when creating LWPOLYLINE.
    - Removes the original SPLINE entities.

    This is a simplification suitable for many workflows. For 3D splines,
    points are projected to XY (Z dropped) because LWPOLYLINE is 2D.
    """
    msp = doc.modelspace()
    splines = list(msp.query("SPLINE"))
    if not splines:
        return

    for spline in splines:  # type: Spline
        # Tolerance controls approximation. Smaller = more vertices, more accurate.
        # Adjust as needed for your use case.
        try:
            points_3d: Iterable[Tuple[float, float, float]] = spline.flattening(distance=0.5)
        except Exception:
            # Fallback if flattening with distance fails; ezdxf also supports via chord_height etc.
            points_3d = spline.flattening(distance=1.0)

        # Project to 2D for LWPOLYLINE
        points_2d = [(x, y) for (x, y, _z) in points_3d]

        if len(points_2d) < 2:
            # Nothing meaningful to create
            msp.delete_entity(spline)
            continue

        # Copy some visual attributes
        attribs = {
            "layer": spline.dxf.layer,
            "color": spline.dxf.color,
            "linetype": spline.dxf.linetype,
            "lineweight": spline.dxf.lineweight,
        }

        lw = msp.add_lwpolyline(points_2d, dxfattribs=attribs)
        # Close polyline if original spline is closed
        if spline.closed:
            lw.close(True)

        # Remove original spline
        msp.delete_entity(spline)


def force_doc_version_2004(doc: Drawing) -> None:
    """Force the DXF document to version AC1018 (R2004).

    ezdxf uses string codes like 'AC1018' (R2004). Setting doc.dxfversion
    before saving will write out the targeted DXF version where possible.
    """
    doc.dxfversion = "AC1018"


@app.route("/", methods=["GET"])
def index():
    return render_template("index.html")


@app.route("/convert", methods=["POST"])
def convert():
    # Validate presence of file
    if "file" not in request.files:
        flash("No file part in the request.")
        return redirect(url_for("index"))

    file = request.files["file"]
    if file.filename == "":
        flash("No file selected.")
        return redirect(url_for("index"))

    if not allowed_file(file.filename):
        flash("Invalid file type. Please upload a .dxf file.")
        return redirect(url_for("index"))

    # Save upload to temp storage
    safe_name = secure_filename(file.filename)
    timestamp = datetime.utcnow().strftime("%Y%m%d-%H%M%S-%f")
    upload_name = f"{Path(safe_name).stem}_{timestamp}.dxf"
    upload_path = UPLOAD_DIR / upload_name
    file.save(str(upload_path))

    try:
        # Read the uploaded DXF
        doc = ezdxf.readfile(str(upload_path))

        # Spline handling: convert model space SPLINE → LWPOLYLINE
        flatten_splines_to_lwpolylines(doc)

        # Force version to AC1018 (DXF 2004)
        force_doc_version_2004(doc)

        # Create converted filename
        out_name = f"{Path(safe_name).stem}_R2004.dxf"
        out_path = CONVERTED_DIR / out_name

        # Save the converted document
        # Note: version is taken from doc.dxfversion (we set to AC1018)
        doc.saveas(str(out_path))

    except (DXFError, OSError) as e:
        flash(f"Failed to process DXF: {e}")
        try:
            upload_path.unlink(missing_ok=True)
        finally:
            return redirect(url_for("index"))
    except Exception as e:  # catch-all for unexpected issues
        flash(f"Unexpected error: {e}")
        try:
            upload_path.unlink(missing_ok=True)
        finally:
            return redirect(url_for("index"))
    finally:
        # Remove the uploaded temp file regardless of success/failure
        upload_path.unlink(missing_ok=True)

    # Redirect to download endpoint; file will be deleted after it's sent
    return redirect(url_for("download_converted", filename=out_name))


@app.route("/converted/<path:filename>", methods=["GET"]) 
def download_converted(filename: str):
    target = CONVERTED_DIR / filename
    if not target.exists():
        flash("Converted file not found.")
        return redirect(url_for("index"))

    response = send_from_directory(CONVERTED_DIR.as_posix(), filename, as_attachment=True)

    # After the response has been sent, delete the converted file to free space
    @response.call_on_close
    def _cleanup():
        try:
            target.unlink(missing_ok=True)
        except Exception:
            # Best-effort cleanup; ignore failures
            pass

    return response


@app.errorhandler(413)
def request_entity_too_large(_):
    flash("File is too large. Please upload a smaller DXF.")
    return redirect(url_for("index"))


if __name__ == "__main__":
    # Get port from environment variable (Render sets this)
    port = int(os.environ.get("PORT", 5000))
    # Running via `python app.py` is handy for quick tests
    app.run(host="0.0.0.0", port=port, debug=False)


