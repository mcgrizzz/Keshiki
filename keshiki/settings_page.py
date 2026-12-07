"""The settings page: Keshiki's pages (web/settings.*) on Kiso's settings shell,
talking to SettingsBridge over pycmd.

The bridge works on plain dicts and takes its Qt side effects as callables,
so it can be tested headless; the dialog keeps its aqt imports local.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

from . import folders, library
from ._kiso import settings as kiso_settings
from .config import ADDON_PACKAGE, DEFAULTS, SUN_MOMENTS, images_in_use, migrate, new_scene, validate
from .schedule import (
    backdrop_look,
    build_look,
    copy_divisor,
    current_turn,
    day_anchors,
    light,
    screen_source,
    showing,
    version_starts,
)
from .schedule import compose as compose_layers
from .sun import location_sun

WEB_DIR = Path(__file__).resolve().parent / "web"
_GEOM_KEY = "keshikiSettings"
THUMB_BATCH = 8
# How the settings window behaves on this computer, apart from the config, so Save and Cancel
# never touch it: preview_in_window (unsaved edits and chosen moments show in Anki's window).
PREFERENCES = library.ADDON_DIR / "user_files" / "preferences.json"


def preferences() -> dict:
    try:
        prefs = json.loads(PREFERENCES.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return prefs if isinstance(prefs, dict) else {}


def set_preference(key: str, value) -> None:
    prefs = preferences()
    prefs[key] = value
    PREFERENCES.parent.mkdir(parents=True, exist_ok=True)
    PREFERENCES.write_text(json.dumps(prefs, indent=1), encoding="utf-8")


def page_html() -> str:
    def read(name):
        return (WEB_DIR / name).read_text(encoding="utf-8")
    # The previews reuse the main window's layer code.
    return kiso_settings.page_html(css=[read("layers.css"), read("settings.css")],
                                   js=[read("layers.js"), read("settings.js")])


def _now():
    now = datetime.now().astimezone()
    return now, now.utcoffset().total_seconds() / 60


def _sun(day_cfg: dict):
    if day_cfg.get("source") != "location":
        return None
    now, offset = _now()
    try:
        return location_sun(now.date(), float(day_cfg["latitude"]), float(day_cfg["longitude"]), offset)
    except (TypeError, ValueError, KeyError):
        return None


def _times(anchors: dict) -> dict:
    """Sunrise and sunset for the page, without the minute-by-minute sun curve."""
    return {"sunrise": anchors["sunrise"], "sunset": anchors["sunset"]}


def addon_version() -> str:
    """The version a build (or a dev sync) marked in manifest.json; "" in the source tree."""
    try:
        return str(json.loads((library.ADDON_DIR / "manifest.json").read_text(encoding="utf-8")).get("human_version", ""))
    except (OSError, ValueError):
        return ""


class SettingsBridge(kiso_settings.Bridge):
    prefix = "keshiki:"

    def __init__(self, mw, renderer=None, *, close: Optional[Callable[[], None]] = None,
                 pick_files: Callable[[], list] = lambda: [], pick_folder: Callable[[], str] = lambda: "",
                 open_folder: Callable[[Path], None] = lambda p: None,
                 in_background: Callable = lambda fn, done, uses_collection=True: done(fn()), eval_js: Callable[[str], None] = lambda js: None):
        super().__init__(close=close)
        self.mw = mw
        self.renderer = renderer
        self.pick_files = pick_files
        self.pick_folder = pick_folder
        self.open_folder = open_folder
        # in_background(fn, done, uses_collection=True): run fn off the main thread, then
        # done(fn's result or exception) on it; uses_collection=False runs it beside the
        # collection's work instead of after it. eval_js reaches the page after the reply has gone.
        self.in_background = in_background
        self.eval_js = eval_js
        # Off: Anki's window keeps what's saved while the settings are open (a slow computer).
        self.in_window = preferences().get("preview_in_window", True) is not False

    def _preview_url(self, name: str) -> str:
        """Where the previews here find a picture: its display copy once it has one (they're too
        small to show the copy's softer detail)."""
        display = getattr(self.renderer, "display", None)
        return display.url(name) if display else library.image_url(name)

    def _window_url(self, cfg: dict):
        """How Anki's window finds an unblurred screen's pictures: copies if the draft asks."""
        display = getattr(self.renderer, "display", None)
        return display.url if display and cfg.get("display_copies") else library.image_url

    def _copy_url(self):
        """How Anki's window finds a blurred screen's copies (schedule.BLUR_COPIES)."""
        display = getattr(self.renderer, "display", None)
        return display.url if display else None

    def saved(self) -> dict:
        return migrate(self.mw.addonManager.getConfig(ADDON_PACKAGE) or {})[0]

    def op_state(self, _arg) -> dict:
        # Linked albums follow their folders: rescanned each time the settings open.
        cfg = self.saved()
        changed, missing = folders.refresh(cfg)
        if changed:
            self.mw.addonManager.writeConfig(ADDON_PACKAGE, cfg)
            if self.renderer:
                self.renderer.set_config(cfg)
        self._thumbs(cfg)
        return {"cfg": cfg, "defaults": migrate({})[0], "images": library.list_images(), "trash": library.list_trash(),
                "linked": folders.pictures(cfg), "missing": missing,
                "templates": {k: new_scene(k) for k in ("single", "day", "progress")},
                "percent": self._percent(), "window": self._window_size(), "in_window": self.in_window,
                "version": addon_version()}

    def _thumbs(self, cfg_or_names) -> None:
        """Make linked pictures' missing thumbnails in the background, a few at a time, handing
        each batch to the page as it's done (keshikiThumbs)."""
        names = cfg_or_names if isinstance(cfg_or_names, list) else list(folders.pictures(cfg_or_names))
        made = library.made_thumbs()
        self._thumb_batches([n for n in names if not library.has_thumb(n, made)])

    def _thumb_batches(self, names: list) -> None:
        if not names:
            return
        batch, rest = names[:THUMB_BATCH], names[THUMB_BATCH:]

        def done(_result) -> None:
            # A picture Qt can't read gets no thumbnail: then the picture itself.
            there = library.made_thumbs()
            made = {n: library.thumb_url(n, there) for n in batch}
            self.eval_js(f"window.keshikiThumbs && keshikiThumbs({json.dumps(made)})")
            self._thumb_batches(rest)

        self.in_background(lambda: folders.make_thumbs(batch), done, uses_collection=False)

    # -- folders ----------------------------------------------------------

    def op_pick_folder(self, _arg) -> str:
        return self.pick_folder() or ""

    def op_folder_info(self, arg) -> dict:
        """How many pictures adding a folder would bring, for the page to say before it's added."""
        try:
            return {"count": len(library.folder_pictures(Path(arg["path"]), bool(arg.get("subfolders"))))}
        except OSError as exc:
            return {"error": str(exc)}

    def op_add_folder(self, arg) -> dict:
        """An album of a folder's pictures: linked (it follows the folder) or copied now."""
        path, subfolders = arg["path"], bool(arg.get("subfolders"))
        name = Path(path).name or "Album"
        try:
            if arg.get("mode") == "copy":
                names = library.import_files([str(p) for p in library.folder_pictures(Path(path), subfolders)])
                return {"scene": new_scene("album", name=name, images=names), "images": library.list_images(),
                        "linked": {}}
            link = library.link_folder(path)
            names = library.scan_link(link, path, subfolders) or []
        except OSError as exc:
            return {"error": f"Couldn't add that folder: {exc}"}
        scene = new_scene("album", name=name, images=names)
        scene["folder"] = {"path": path, "link": link, "subfolders": subfolders}
        self._thumbs(names)
        made = library.made_thumbs()
        return {"scene": scene, "linked": {n: library.picture_info(n, made) for n in names}}

    def op_rescan(self, folder) -> dict:
        names = folders.scan(folder)
        if names is None:
            return {"missing": True}
        hidden = folder.get("hidden") or []
        self._thumbs(names + hidden)
        made = library.made_thumbs()
        return {"images": names, "hidden": hidden, "linked": {n: library.picture_info(n, made) for n in names + hidden}}

    def _window_size(self) -> list:
        """The main area's shape, so the image picker can show what it will crop."""
        central = getattr(getattr(self.mw, "form", None), "centralwidget", None)
        return [central.width(), central.height()] if central and central.height() else [16, 10]

    def op_new_scene(self, arg) -> dict:
        return new_scene(arg.get("kind", "single"), name=arg.get("name", ""), image=arg.get("image", ""),
                         images=arg.get("images") or ())

    def op_save(self, cfg) -> dict:
        cfg, _ = migrate(cfg)
        errors = validate(cfg)
        if errors:
            return {"errors": errors}
        self.mw.addonManager.writeConfig(ADDON_PACKAGE, cfg)
        library.prune_links(folders.links_in_use(cfg))   # folders no album links any more
        if self.renderer:
            self.renderer.preview = None
            self.renderer.set_config(cfg)
        self.dirty = False
        return {"cfg": cfg}

    def op_draft(self, cfg) -> None:
        # Unsaved edits show live in the main window until Save or Cancel (unless that's off).
        if self.renderer:
            self.renderer.set_preview(migrate(cfg)[0] if cfg and self.in_window else None)

    def op_in_window(self, on) -> None:
        """Turn previewing in Anki's window on or off, for good. The page sends its draft and
        moments again afterwards, which show only when it's on."""
        self.in_window = bool(on)
        set_preference("preview_in_window", self.in_window)
        if self.renderer and not self.in_window:
            self.renderer.set_preview(None)
            if self.renderer.scene_look is not None:
                self.renderer.show_scene_moment(None)

    def op_end_moment(self, _arg) -> None:
        if self.renderer and self.renderer.scene_look is not None:
            self.renderer.show_scene_moment(None)

    def op_import(self, _arg) -> dict:
        added = library.import_files(self.pick_files())
        return {"images": library.list_images(), "added": added}

    # -- the trash: unused pictures go there, and come back or go for good ----------

    def op_trash(self, names) -> dict:
        # The page offers only pictures no scene uses; the saved settings are checked too.
        used = set(images_in_use(self.saved()))
        library.trash([n for n in names if n not in used])
        return {"images": library.list_images(), "trash": library.list_trash()}

    def op_restore(self, names) -> dict:
        library.restore(names)
        return {"images": library.list_images(), "trash": library.list_trash()}

    def op_empty_trash(self, _arg) -> dict:
        library.empty_trash()
        return {"trash": library.list_trash()}

    def op_open_folder(self, arg) -> Optional[dict]:
        """Open the image library's folder, or (arg {"path"}) a linked album's, in the system's
        file manager."""
        if arg and arg.get("path"):
            folder = Path(arg["path"]).expanduser()
            if not folder.is_dir():
                return {"error": "Can't find this folder."}
            self.open_folder(folder)
            return None
        library.IMAGES.mkdir(parents=True, exist_ok=True)
        self.open_folder(library.IMAGES)
        return None

    def op_compose(self, arg) -> dict:
        """One scene at a given position, for the scene editor's preview and timeline."""
        scene, day_cfg = arg["scene"], arg.get("day") or DEFAULTS["day"]
        anchors = day_anchors(day_cfg, _sun(day_cfg))
        position = float(arg.get("position") or 0)
        layers = compose_layers(scene, position, anchors)
        # The tint follows the clock: the scrubbed time for a day cycle, now for anything else,
        # or the minute asked for (the light preview on the Day & time page).
        now, _ = _now()
        minute = (float(arg["minute"]) if arg.get("minute") is not None
                  else position if scene.get("kind") == "day" else now.hour * 60 + now.minute)
        layers = light(layers, arg.get("light") or DEFAULTS["light"], minute, anchors, library.image_stats,
                       library.lights_url, kind=scene.get("kind"))
        focus = arg.get("images") or {}
        out = [dict(layer, src=self._preview_url(layer["image"]),
                    **{k: (focus.get(layer["image"]) or {}).get(k, 50) for k in ("x", "y")}) for layer in layers]
        if self.renderer and "show" in arg:
            # The scrubbed moment in Anki's main window too, with the current screen's dim and blur.
            moment = None
            if arg["show"] and out and self.in_window:
                cfg = migrate(arg.get("cfg") or {})[0]
                _, look = screen_source(cfg, self.renderer.screen())
                divisor, copy_url = copy_divisor(float(look.get("blur") or 0)), self._copy_url()
                url = (lambda n: copy_url(n, divisor)) if divisor and copy_url else self._window_url(cfg)
                moment = {"layers": [dict(layer, src=url(layer["image"])) for layer in out],
                          "dim": round(float(look.get("dim") or 0) / 100, 3),
                          "blur": float(look.get("blur") or 0), "fade": int(arg.get("fade") or 0), **backdrop_look(cfg, look)}
            if moment or self.renderer.scene_look is not None:
                self.renderer.show_scene_moment(moment)
        return {
            "layers": out,
            "marks": [{"start": start, "fade": fade, "label": v.get("label", ""), "image": v["image"],
                       "index": next(i for i, x in enumerate(scene["versions"]) if x is v)}
                      for start, fade, v in version_starts(scene, anchors)],
            "anchors": _times(anchors),
        }

    def op_look(self, arg) -> Optional[dict]:
        """What a screen would show right now with the draft config."""
        cfg = migrate(arg["cfg"])[0]
        now, offset = _now()
        # "done": the deck list as it looks once everything is studied today.
        done = arg["screen"] == "done"
        return build_look(cfg, "main" if done else arg["screen"], all_done=(lambda: True) if done else self._all_done, minute_of_day=now.hour * 60 + now.minute,
                          now_minutes=int(now.timestamp() / 60 + offset),
                          launch_seed=getattr(self.renderer, "launch_seed", 0), sun=_sun(cfg["day"]),
                          percent_done=self._percent, image_url=self._preview_url,
                          image_stats=library.image_stats, image_lights=library.lights_url,
                          chosen=getattr(self.renderer, "chosen", None))

    def op_moment_at(self, arg) -> None:
        """Anki's window as its screen would look at a minute of today, with the draft config
        (the Today strip on the Day & time page), until end_moment."""
        if not self.renderer or not self.in_window:
            return
        cfg = migrate(arg["cfg"])[0]
        now, offset = _now()
        look = build_look(cfg, self.renderer.screen(), all_done=self._all_done, minute_of_day=float(arg["minute"]),
                          now_minutes=int(now.timestamp() / 60 + offset),
                          launch_seed=getattr(self.renderer, "launch_seed", 0), sun=_sun(cfg["day"]),
                          percent_done=self._percent, image_url=self._window_url(cfg),
                          image_stats=library.image_stats, image_lights=library.lights_url,
                          chosen=getattr(self.renderer, "chosen", None), copy_url=self._copy_url())
        if look:
            look["fade"] = 120   # dragging: each step eases into the next
        self.renderer.show_scene_moment(look)

    def op_showing(self, arg) -> dict:
        """What each screen of Anki's window shows now ({"scene", "image"} for an album's
        picture), for marking it in the album editor: with the config the window uses (the draft
        once it has reached it, else the saved one), and by name, since the page's numbering may
        differ from it."""
        active = getattr(self.renderer, "active_config", None)
        cfg = active() if active else migrate(arg["cfg"])[0]
        now, offset = _now()
        return {screen: showing(cfg, current_turn(
                    cfg, screen, now_minutes=int(now.timestamp() / 60 + offset),
                    launch_seed=getattr(self.renderer, "launch_seed", 0), all_done=self._all_done,
                    chosen=getattr(self.renderer, "chosen", None)))
                for screen in ("main", "study")}

    def op_show_now(self, arg) -> dict:
        """Show an album's picture ({"scene", "image"}) in Anki's window now, until its screen's
        shuffle moves on. Not a setting: it takes effect at once, saved or not."""
        if self.renderer:
            self.renderer.choose(arg["scene"], arg["image"])
        return self.op_showing(arg)

    def op_locate(self, _arg) -> dict:
        """Start a location lookup; the page hears back through keshikiLocated()."""
        from .locate import approximate_location

        def run():
            try:
                return approximate_location()
            except Exception as exc:
                return {"error": f"Couldn't find your location ({exc}). Enter it by hand."}

        def done(result):
            self.eval_js(f"window.keshikiLocated && keshikiLocated({json.dumps(result)})")

        self.in_background(run, done)
        return {"started": True}

    def op_daylight(self, arg) -> dict:
        """How a light grey wall looks every 10 minutes today, for the strip on the Day & time page."""
        from .daylight import grey_seen
        from .sun import elevation_at
        day_cfg = arg.get("day") or DEFAULTS["day"]
        anchors = day_anchors(day_cfg, _sun(day_cfg))
        strength = float(arg.get("strength", 70)) / 100
        return {"samples": [grey_seen(elevation_at(anchors["curve"], m), strength) for m in range(0, 1441, 10)],
                "anchors": _times(anchors)}

    def op_moments(self, arg) -> list:
        """The sun's named moments with today's times, for the day-cycle version rows."""
        from .sun import crossing
        day_cfg = arg.get("day") or DEFAULTS["day"]
        curve = day_anchors(day_cfg, _sun(day_cfg))["curve"]
        return [{"key": key, "direction": direction, "degrees": degrees, "name": name,
                 "time": round(crossing(curve, degrees, direction == "rising"))}
                for key, direction, degrees, name in SUN_MOMENTS]

    def op_sun(self, day_cfg) -> Optional[dict]:
        times = _sun(dict(day_cfg, source="location"))
        return {"sunrise": times[0], "sunset": times[1]} if times else None

    def _all_done(self) -> bool:
        if self.renderer and getattr(self.mw, "col", None):
            try:
                return self.renderer.all_done()
            except Exception:
                pass
        return False

    def _percent(self) -> float:
        if self.renderer and getattr(self.mw, "col", None):
            try:
                return self.renderer.percent_done()
            except Exception:
                pass
        return 0.0


def open_settings(mw, renderer) -> None:
    make_dialog(mw, renderer).exec()


def make_dialog(mw, renderer):
    from aqt.qt import QFileDialog
    from aqt.utils import openFolder

    def bridge(dlg, web):
        def pick_files():
            paths, _ = QFileDialog.getOpenFileNames(
                dlg, "Add background images", "", "Images (" + " ".join("*" + e for e in library.EXTENSIONS) + ")")
            return paths

        def pick_folder():
            return QFileDialog.getExistingDirectory(dlg, "Add a folder of pictures")

        def eval_js(js):
            from aqt.qt import sip
            if not sip.isdeleted(web):   # a background answer may come after the window has closed
                web.eval(js)

        def in_background(fn, done, uses_collection=True):
            mw.taskman.run_in_background(fn, lambda future: done(future.result()), uses_collection=uses_collection)

        return SettingsBridge(mw, renderer, pick_files=pick_files, pick_folder=pick_folder,
                              open_folder=lambda p: openFolder(str(p)),
                              in_background=in_background, eval_js=eval_js)

    def finished():
        if renderer:
            renderer.scene_look = None
            renderer.set_preview(None)

    return kiso_settings.make_dialog(mw, title="Keshiki", html=page_html(), bridge=bridge,
                                     geom_key=_GEOM_KEY, on_finished=finished)
