"""Compact, brightness-tolerant fingerprints for comparing pictures."""

from PIL import Image, ImageOps, ImageStat


def difference_hash(picture):
    pixels = picture.convert("L").resize((9, 8), Image.Resampling.LANCZOS).tobytes()
    value = 0
    for y in range(8):
        for x in range(8):
            value = (value << 1) | (pixels[y * 9 + x] > pixels[y * 9 + x + 1])
    return f"{value:016x}"


def picture_fingerprint(picture):
    """Record the full picture and a few common center crops."""
    image = ImageOps.exif_transpose(picture)
    if image.has_transparency_data:
        rgba = image.convert("RGBA")
        image = Image.new("RGB", rgba.size)
        image.paste(rgba, mask=rgba.getchannel("A"))
    gray = image.convert("L")
    gray.thumbnail((384, 384), Image.Resampling.LANCZOS)
    views = [gray]
    width, height = gray.size
    for fraction in (0.9, 0.8):
        left = round(width * (1 - fraction) / 2)
        top = round(height * (1 - fraction) / 2)
        views.append(gray.crop((left, top, width - left, height - top)))
    # Also compare the visible upper part of a typical portrait render. This
    # helps with older Shorts whose source has been removed and captions baked in.
    portrait = ImageOps.fit(gray, (90, 160), Image.Resampling.LANCZOS)
    views.append(portrait.crop((0, 0, 90, 124)))

    signatures = []
    for view in views:
        grid = view.resize((12, 12), Image.Resampling.LANCZOS)
        if ImageStat.Stat(grid).stddev[0] < 7:
            continue
        normalized = ImageOps.autocontrast(grid, cutoff=2)
        edges = difference_hash(view) + difference_hash(
            view.transpose(Image.Transpose.ROTATE_90)
        )
        signatures.append((edges, normalized.tobytes().hex()))
    return signatures


def unpack_picture(signature):
    return tuple((int(edges, 16), bytes.fromhex(grid)) for edges, grid in signature)


def near_picture(first, second):
    for first_edges, first_grid in first:
        for second_edges, second_grid in second:
            if (first_edges ^ second_edges).bit_count() > 13:
                continue
            # Confirm the edge hash against a spatial luminance pattern. The
            # hash alone can collide for similarly lit, unrelated pictures.
            if sum(abs(a - b) for a, b in zip(first_grid, second_grid)) <= 12 * 144:
                return True
    return False
