"""Local translation tracking and bounded contour profile matching (YX)."""

import numpy as np
from scipy import ndimage as ndi
from scipy.signal import correlate

SEARCH = 16
BAND = 7
PADDING = SEARCH + BAND + 3
MAX_PIXELS = 512**2
MAX_COMPONENTS = 32


class Uncertain(Exception):
    """The previous outline is safer than a new prediction."""


def _image(raw):
    a = np.asarray(raw, dtype=np.float64)
    finite = np.isfinite(a)
    if not finite.all():
        if finite.mean() < 0.995:
            raise Uncertain("Too many missing image pixels.")
        a = np.where(finite, a, np.median(a[finite]))
    # Rescale each slice separately. Keep sparse signals, discard isolated hot pixels.
    low, high = np.percentile(a, [0.1, 99.9])
    if high <= low:
        raise Uncertain("No reliable contrast in this crop.")
    return ndi.gaussian_filter(np.clip((a - low) / (high - low), 0, 1), 0.85)


def _match(source, target, support, minimum):
    """Masked, zero-mean normalized cross-correlation over integer translations."""
    weight = support.astype(np.float64)
    n = weight.sum()
    template = (source - source[support].mean()) * weight
    energy = np.sum(template**2)
    if energy < n * 1e-5:
        raise Uncertain("No texture near the source outline.")
    search = np.pad(target, SEARCH, mode="edge")

    def corr(a, b):
        return correlate(a, b, mode="valid", method="fft")

    variance = corr(search**2, weight) - corr(search, weight)**2 / n
    score = corr(search, template) / np.sqrt(energy * np.maximum(variance, n * 1e-5))
    iy, ix = np.unravel_index(score.argmax(), score.shape)
    peak = min(1.0, float(score[iy, ix]))
    if peak < minimum:
        raise Uncertain("No reliable match on the next slice.")
    # A second, spatially distinct peak can indicate two plausible objects.
    peaks = score == ndi.maximum_filter(score, size=5)
    yy, xx = np.ogrid[:score.shape[0], :score.shape[1]]
    other = peaks & ((yy - iy)**2 + (xx - ix)**2 > 6**2)
    if np.any(score[other] >= peak - 0.035):
        raise Uncertain("Several locations match the previous outline.")
    return (int(iy) - SEARCH, int(ix) - SEARCH), peak


def _profile(source, target, signed, shift):
    """Match short intensity profiles along the source boundary's outward normals."""
    edge = signed == 1
    y, x = np.nonzero(edge)
    if not len(x) or len(x) > 8192:
        raise Uncertain("The boundary is missing or too complex.")
    gy, gx = np.gradient(ndi.gaussian_filter(signed, 1.5))
    norm = np.maximum(np.hypot(gy[edge], gx[edge]), 1e-6)
    ny, nx = -gy[edge] / norm, -gx[edge] / norm
    width = 4
    steps = np.arange(-BAND, BAND + 1)

    def samples(image, radius, dy=0, dx=0):
        d = np.arange(-radius, radius + 1)[:, None]
        coords = (y + dy + d * ny, x + dx + d * nx)
        return ndi.map_coordinates(image, coords, order=1, mode="nearest")

    template = samples(source, width)
    search = samples(target, width + BAND, *shift)
    windows = np.lib.stride_tricks.sliding_window_view(search, len(template), axis=0)
    error = np.mean((windows - template.T)**2, axis=2)
    error += 0.0007 * steps[:, None]**2
    offset = steps[error.argmin(axis=0)]
    field = np.zeros_like(source)
    field[edge] = offset
    # Neighboring contour points should move together. Extend their average
    # displacement into the band and transport the resulting level set.
    weights = ndi.gaussian_filter(edge.astype(float), 2)
    change = ndi.gaussian_filter(field, 2) / np.maximum(weights, 1e-6)
    updated = (signed - 0.5 * np.sign(signed) + change) > 0
    return ndi.shift(updated, shift, order=0, cval=False)


def _topology(mask):
    return ndi.label(mask)[1], ndi.label(ndi.binary_fill_holes(mask) & ~mask)[1]


def _track_one(source, target, mask):
    signed = ndi.distance_transform_edt(mask) - ndi.distance_transform_edt(~mask)
    background = (signed <= -4) & (signed >= -9)
    if not background.any():
        raise Uncertain("Too little background around the outline.")
    bg = np.median(source[background])
    difference = np.median(source[mask]) - bg
    rim = np.median(source[signed == 1]) - bg
    # A thin rim contributes fewer matching pixels than a solid object.
    # Allow a weaker peak for a pronounced rim with little interior contrast.
    membrane = abs(rim) > max(0.15, 2 * abs(difference))
    shift, score = _match(source, target, signed >= -9, 0.4 if membrane else 0.55)
    # Constant padding is important for boundary objects: never wrap the crop.
    initial = ndi.shift(mask, shift, order=0, cval=False)
    if initial.sum() < 0.75 * mask.sum():
        raise Uncertain("The object may have moved outside the image.")
    predicted = _profile(source, target, signed, shift)
    ratio = predicted.sum() / mask.sum()
    if not 0.4 <= ratio <= 2.25 or _topology(predicted) != _topology(mask):
        raise Uncertain("The area, parts or holes changed too much.")
    return predicted, dict(
        dx=shift[1], dy=shift[0], correlation=score,
        appearance="rim" if membrane else "region",
    )


def track(source, target, mask):
    """Track disconnected parts independently. Abstain on any uncertain part."""
    if mask.ndim != 2 or source.shape != mask.shape or target.shape != mask.shape:
        raise ValueError("Expected two matching single-channel slice crops.")
    if min(mask.shape) < 2 or not mask.any():
        raise Uncertain("Too little image around the outline.")
    labels, count = ndi.label(mask)
    if count > MAX_COMPONENTS:
        raise ValueError("Select fewer components for tracked contour.")
    source, target = _image(source), _image(target)
    out = np.zeros_like(mask)
    matches = []
    work = 0
    for label, bounds in enumerate(ndi.find_objects(labels), 1):
        crop = tuple(slice(max(0, s.start - PADDING), s.stop + PADDING) for s in bounds)
        part = labels[crop] == label
        work += part.size
        if work > 2 * MAX_PIXELS:
            raise ValueError("Select a smaller region for tracked contour.")
        proposal, match = _track_one(source[crop], target[crop], part)
        out[crop] |= proposal
        matches.append(match)
    if _topology(out) != _topology(mask):
        raise Uncertain("The proposed contours would merge or lose a hole.")
    return out, matches
