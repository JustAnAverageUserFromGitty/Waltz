"""Printed sheet music: the size of a score's pages, and each page drawn as a picture."""


def sizes(pdf_path):
    """[[width, height]] of each page (in points)."""
    import pymupdf
    with pymupdf.open(str(pdf_path)) as doc:
        return [[round(p.rect.width, 1), round(p.rect.height, 1)] for p in doc]


def page_png(pdf_path, n, width):
    """Page n (from 0) drawn from the PDF, `width` pixels wide: sharp at the phone's own screen
    size, and small (16 shades of grey are plenty for printed music)."""
    import io
    import pymupdf
    from PIL import Image
    with pymupdf.open(str(pdf_path)) as doc:
        page = doc[n]
        zoom = width / page.rect.width
        pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), colorspace=pymupdf.csGRAY, alpha=False)
        im = Image.frombytes("L", (pix.width, pix.height), pix.samples)
    out = io.BytesIO()
    im.quantize(16).save(out, "PNG", optimize=True)
    return out.getvalue()
