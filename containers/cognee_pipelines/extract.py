import csv
import io
import os
import subprocess
import warnings
from codecs import BOM_UTF16_BE, BOM_UTF16_LE, BOM_UTF32_BE, BOM_UTF32_LE
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

from docx import Document
from docx.table import Table
from PIL import Image, ImageOps, ImageSequence
from pillow_heif import register_heif_opener
from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE
from python_calamine import CalamineWorkbook


register_heif_opener()

TEXT_EXTENSIONS = {".txt", ".md", ".markdown", ".rst", ".csv", ".tsv", ".log", ".json", ".xml", ".yaml", ".yml"}
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".jfif", ".tif", ".tiff", ".bmp", ".webp", ".gif", ".heic", ".heif", ".avif"}
EXCEL_EXTENSIONS = {".xls", ".xlsx", ".xlsm", ".xlsb"}


def extraction_type(extension, mime_type):
    if extension in EXCEL_EXTENSIONS:
        return "excel", extension
    if extension == ".docx" or mime_type == "application/vnd.openxmlformats-officedocument.wordprocessingml.document":
        return "word", ".docx"
    if extension == ".doc" or mime_type == "application/msword":
        return "word", ".doc"
    if extension == ".pptx" or mime_type == "application/vnd.openxmlformats-officedocument.presentationml.presentation":
        return "powerpoint", ".pptx"
    if extension == ".ppt" or mime_type == "application/vnd.ms-powerpoint":
        return "powerpoint", ".ppt"
    if extension == ".pdf" or mime_type == "application/pdf":
        return "pdf", ".pdf"
    if extension in IMAGE_EXTENSIONS or mime_type in {"image/jpeg", "image/png", "image/tiff", "image/webp"}:
        return "image", extension or ".img"
    if extension in TEXT_EXTENSIONS or mime_type == "text/plain":
        return "text", extension or ".txt"
    return None


def run_tool(*args):
    result = subprocess.run(args, capture_output=True, timeout=120, check=False)
    if result.returncode != 0:
        raise ValueError(f"{args[0]} exited with status {result.returncode}")
    return result.stdout.decode("utf-8")


def read_text(path):
    data = path.read_bytes()
    if data.startswith((BOM_UTF32_LE, BOM_UTF32_BE)):
        return data.decode("utf-32")
    if data.startswith((BOM_UTF16_LE, BOM_UTF16_BE)):
        return data.decode("utf-16")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252")


def read_word_blocks(document):
    for block in document.iter_inner_content():
        if isinstance(block, Table):
            for row in block.rows:
                yield "\t".join("\n".join(read_word_blocks(cell)) for cell in row.cells)
        else:
            yield block.text


@contextmanager
def office_document(path, extension):
    if path.suffix == f".{extension}":
        yield path
        return
    with TemporaryDirectory() as temp:
        destination = Path(temp)
        profile = (destination / "profile").as_uri()
        run_tool("libreoffice", f"-env:UserInstallation={profile}", "--headless",
                 "--convert-to", extension, "--outdir", temp, str(path))
        yield destination / f"{path.stem}.{extension}"


def read_word(path):
    with office_document(path, "docx") as document:
        return "\n".join(read_word_blocks(Document(document)))


def read_slide_shapes(shapes):
    for shape in shapes:
        if shape.shape_type == MSO_SHAPE_TYPE.GROUP:
            yield from read_slide_shapes(shape.shapes)
        elif shape.has_table:
            for row in shape.table.rows:
                yield "\t".join(cell.text for cell in row.cells)
        elif shape.has_text_frame and shape.text.strip():
            yield shape.text.replace("\v", "\n")


def read_powerpoint(path):
    slides = []
    with office_document(path, "pptx") as document:
        for number, slide in enumerate(Presentation(document).slides, start=1):
            lines = [f"Slide {number}", *read_slide_shapes(slide.shapes)]
            if slide.has_notes_slide:
                notes = slide.notes_slide.notes_text_frame
                if notes is not None and notes.text.strip():
                    lines.extend(("Speaker notes", notes.text.replace("\v", "\n")))
            slides.append("\n".join(lines))
    return "\n\n".join(slides)


def read_excel(path):
    output = io.StringIO()
    writer = csv.writer(output, lineterminator="\n")
    with CalamineWorkbook.from_path(str(path)) as workbook:
        for name in workbook.sheet_names:
            output.write(f"Sheet: {name}\n")
            for row in workbook.get_sheet_by_name(name).iter_rows():
                if any(value not in ("", None) for value in row):
                    writer.writerow(row)
            output.write("\n")
    return output.getvalue()


def ocr(path):
    return run_tool("tesseract", str(path), "stdout", "-l", os.getenv("OCR_LANGUAGES", "eng")).strip()


def read_picture(path):
    prepared = path.with_name("ocr.png")
    with warnings.catch_warnings():
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        with Image.open(path) as image:
            pages = ImageSequence.Iterator(image) if image.format == "TIFF" else [image]
            texts = []
            for page in pages:
                page.thumbnail((4000, 4000))
                rgba = ImageOps.exif_transpose(page).convert("RGBA")
                background = Image.new("RGB", rgba.size, "white")
                background.paste(rgba, mask=rgba.getchannel("A"))
                background.save(prepared)
                texts.append(ocr(prepared))
    return "\n\n".join(texts)


def read_pdf(path):
    text = run_tool("pdftotext", "-layout", "-enc", "UTF-8", str(path), "-")
    pages = text.removesuffix("\f").split("\f")
    raster = path.with_name("pdf-page")
    for index, page in enumerate(pages):
        if not page.strip():
            number = str(index + 1)
            run_tool("pdftoppm", "-f", number, "-l", number, "-scale-to", "2600",
                     "-png", "-singlefile", str(path), str(raster))
            pages[index] = ocr(raster.with_suffix(".png"))
    return "\n\n".join(page.strip() for page in pages)


def extract(path, kind):
    if kind == "text":
        return read_text(path)
    if kind == "word":
        return read_word(path)
    if kind == "excel":
        return read_excel(path)
    if kind == "powerpoint":
        return read_powerpoint(path)
    if kind == "pdf":
        return read_pdf(path)
    return read_picture(path)
