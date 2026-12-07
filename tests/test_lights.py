import pytest

from keshiki import library
from keshiki.library import light_score


def test_a_warm_window_in_the_dark_is_a_light():
    assert light_score(0.95, 0.75, 0.4, local=0.15) > 0.8


def test_a_pale_moonlit_cloud_is_not():
    # Bright-ish and bluish, and about as bright as what's around it.
    assert light_score(0.55, 0.6, 0.75, local=0.5) < 0.05


def test_a_star_is_a_light_but_the_sky_around_it_is_not():
    assert light_score(0.7, 0.72, 0.78, local=0.12) > 0.5
    assert light_score(0.1, 0.12, 0.3, local=0.12) == 0


# -- finding them in a picture ---------------------------------------------------------------

def night_picture(path, w=640, h=360):
    """A dark sky with warm windows, white stars and a pale cloud, in noise."""
    import random

    qt = pytest.importorskip("aqt.qt")
    rnd = random.Random(7)
    img = qt.QImage(w, h, qt.QImage.Format.Format_RGB32)
    img.fill(qt.QColor(18, 22, 40))
    p = qt.QPainter(img)
    p.fillRect(w // 3, h // 5, w // 4, h // 8, qt.QColor(95, 100, 125))   # cloud
    for _ in range(160):
        x, y, s = rnd.randrange(w), rnd.randrange(h), rnd.choice((1, 2, 4))
        p.fillRect(x, y, s, s, qt.QColor(250, 200, 110) if rnd.random() < 0.6 else qt.QColor(235, 238, 245))
    for _ in range(3000):
        v = rnd.randrange(60, 140)
        p.fillRect(rnd.randrange(w), rnd.randrange(h), 1, 1, qt.QColor(v, v, v))
    p.end()
    assert img.save(str(path), "PNG")
    return path


def blurred(small):
    qt = pytest.importorskip("aqt.qt")
    w, h = small.width(), small.height()
    step = max(2, w // 40)
    keep, smooth = qt.Qt.AspectRatioMode.IgnoreAspectRatio, qt.Qt.TransformationMode.SmoothTransformation
    return small.scaled(max(1, w // step), max(1, h // step), keep, smooth).scaled(w, h, keep, smooth)


def test_finding_lights_skips_only_pixels_that_cant_be_lights(tmp_path):
    qt = pytest.importorskip("aqt.qt")
    small = qt.QImage(str(night_picture(tmp_path / "night.png"))).convertToFormat(qt.QImage.Format.Format_ARGB32)
    around = blurred(small)
    w, h = small.width(), small.height()
    px = bytes(small.constBits().asarray(small.sizeInBytes()))
    bg = bytes(around.constBits().asarray(around.sizeInBytes()))
    # Every pixel scored, one by one.
    want = bytearray(w * h)
    for y in range(h):
        for x in range(w):
            i, j = y * small.bytesPerLine() + 4 * x, y * around.bytesPerLine() + 4 * x
            local = (0.2126 * bg[j + 2] + 0.7152 * bg[j + 1] + 0.0722 * bg[j]) / 255
            score = light_score(px[i + 2] / 255, px[i + 1] / 255, px[i] / 255, local)
            if score > 0.02:
                want[y * w + x] = int(score * 255)
    mask, lit = library.light_mask(small, around)
    assert mask == want and lit == sum(1 for v in want if v) > 0
    assert library.find_lights(tmp_path / "night.png", tmp_path / "lights.png")
    assert (tmp_path / "lights.png").is_file() and not (tmp_path / "lights.png.part").exists()


def test_a_pictures_colours_are_measured_from_its_pixels(tmp_path, monkeypatch):
    qt = pytest.importorskip("aqt.qt")
    monkeypatch.setattr(library, "IMAGES", tmp_path)
    monkeypatch.setattr(library, "THUMBS", tmp_path / "thumbs")
    img = qt.QImage(120, 80, qt.QImage.Format.Format_RGB32)
    img.fill(qt.QColor(200, 100, 50))
    p = qt.QPainter(img)
    p.fillRect(0, 0, 60, 80, qt.QColor(0, 100, 250))
    p.end()
    img.save(str(tmp_path / "two.png"))
    stats = library._measure("two.png")
    assert stats["mean"] == pytest.approx([100 / 255, 100 / 255, 150 / 255], abs=2e-3)
    assert stats["std"] == pytest.approx([100 / 255, 0, 100 / 255], abs=3e-3)


def test_stats_are_measured_once_and_kept(tmp_path, monkeypatch):
    qt = pytest.importorskip("aqt.qt")
    monkeypatch.setattr(library, "IMAGES", tmp_path)
    monkeypatch.setattr(library, "THUMBS", tmp_path / "thumbs")
    monkeypatch.setattr(library, "_stats", {})
    img = qt.QImage(40, 30, qt.QImage.Format.Format_RGB32)
    img.fill(qt.QColor(240, 240, 240))
    img.save(str(tmp_path / "day.png"))
    assert not library.known_stats("day.png")
    library.warm_stats(["day.png", "gone.png"])   # one that can't be read is no trouble
    assert library.known_stats("day.png") and library.image_stats("day.png")["lights"] is False
    assert (tmp_path / "thumbs" / "day.png.stats.json").is_file()
    assert library.image_stats("gone.png") is None
