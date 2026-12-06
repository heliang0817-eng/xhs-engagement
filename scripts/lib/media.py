from pathlib import Path

MAX_IMAGE_BYTES = 20 * 1024 * 1024
SUFFIX_FORMATS = {
    ".jpg": "jpeg", ".jpeg": "jpeg", ".png": "png", ".webp": "webp",
}


def _jpeg_dimensions(data):
    if not data.startswith(b"\xff\xd8"):
        return None
    offset = 2
    sof_markers = {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}
    while offset + 4 <= len(data):
        if data[offset] != 0xFF:
            offset += 1
            continue
        while offset < len(data) and data[offset] == 0xFF:
            offset += 1
        if offset >= len(data):
            break
        marker = data[offset]
        offset += 1
        if marker in {0xD8, 0xD9}:
            continue
        if offset + 2 > len(data):
            break
        length = int.from_bytes(data[offset:offset + 2], "big")
        if length < 2 or offset + length > len(data):
            break
        if marker in sof_markers and length >= 7:
            height = int.from_bytes(data[offset + 3:offset + 5], "big")
            width = int.from_bytes(data[offset + 5:offset + 7], "big")
            return width, height
        offset += length
    return None


def _webp_dimensions(data):
    if len(data) < 30 or data[:4] != b"RIFF" or data[8:12] != b"WEBP":
        return None
    chunk = data[12:16]
    if chunk == b"VP8X":
        return 1 + int.from_bytes(data[24:27], "little"), 1 + int.from_bytes(data[27:30], "little")
    if chunk == b"VP8 " and data[23:26] == b"\x9d\x01\x2a":
        return int.from_bytes(data[26:28], "little") & 0x3FFF, int.from_bytes(data[28:30], "little") & 0x3FFF
    if chunk == b"VP8L" and data[20] == 0x2F:
        bits = int.from_bytes(data[21:25], "little")
        return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
    return None


def inspect_image(path):
    path = Path(path)
    try:
        data = path.read_bytes()
    except OSError:
        return {"issues": ["image_file_unreadable"]}
    issues = []
    if len(data) > MAX_IMAGE_BYTES:
        issues.append("image_file_too_large")
    image_format = None
    dimensions = None
    if data.startswith(b"\xff\xd8"):
        image_format = "jpeg"
        dimensions = _jpeg_dimensions(data)
    elif data.startswith(b"\x89PNG\r\n\x1a\n") and len(data) >= 24:
        image_format = "png"
        dimensions = int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
    elif data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        image_format = "webp"
        dimensions = _webp_dimensions(data)
    else:
        issues.append("invalid_or_unsupported_image_content")
    expected = SUFFIX_FORMATS.get(path.suffix.lower())
    if expected is None:
        issues.append("unsupported_browser_image_suffix")
    elif image_format and expected != image_format:
        issues.append("image_suffix_content_mismatch")
    if image_format and dimensions is None:
        issues.append("image_dimensions_unreadable")
    elif dimensions and (dimensions[0] <= 0 or dimensions[1] <= 0):
        issues.append("invalid_image_dimensions")
    return {
        "issues": issues,
        "format": image_format,
        "width": dimensions[0] if dimensions else None,
        "height": dimensions[1] if dimensions else None,
        "size_bytes": len(data),
    }
