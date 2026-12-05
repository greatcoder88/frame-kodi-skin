#!/usr/bin/env python3
"""Run Frame's packaged skin in Kodi against two deterministic add-on rows."""

from bisect import bisect_left
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import statistics
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.request import urlopen
from zipfile import ZipFile


ROOT = Path(__file__).resolve().parents[1]
PROFILE = Path.home() / ".var/app/tv.kodi.Kodi/data"
ARTIFACTS = ROOT / "artifacts/frame-gui"
MOVIES = "plugin://plugin.video.pov/?action=movies"
SHOWS = "plugin://plugin.video.pov/?action=tvshows"
PLAYBACK_FIXTURE = PROFILE / "userdata/frame-playback.mkv"
# Compare against the previous Frame release.
BASELINE = "62dcb81eb3e82ccddaa0ba442cff7a5de692ba8f"
METRICS = {}
DEPENDENCIES = {
    "certifi": "2023.5.7",
    "chardet": "5.1.0",
    "idna": "3.4.0",
    "urllib3": "1.26.16+matrix.1",
    "requests": "2.31.0",
}


def stage_dependency(item):
    name, version = item
    addon_id = f"script.module.{name}"
    filename = f"{addon_id}-{version}.zip"
    url = f"https://mirrors.kodi.tv/addons/omega/{addon_id}/{filename}"
    target = ROOT / "dist/frame-dependencies" / filename
    target.parent.mkdir(parents=True, exist_ok=True)
    if not target.exists():
        with urlopen(url, timeout=30) as response, target.open("wb") as output:
            shutil.copyfileobj(response, output)
    with ZipFile(target) as archive:
        archive.extractall(PROFILE / "addons")


def stage_profile(packages):
    addons = PROFILE / "addons"
    addons.mkdir(parents=True, exist_ok=True)
    for addon_id in ("skin.frame", "script.frame.nimbus"):
        package, = packages.glob(f"{addon_id}-*.zip")
        with ZipFile(package) as archive:
            archive.extractall(addons)
    with ThreadPoolExecutor() as pool:
        list(pool.map(stage_dependency, DEPENDENCIES.items()))

    fixture = addons / "plugin.video.pov"
    shutil.copytree(ROOT / "tools/test-fixtures/plugin.video.pov", fixture)
    posters = fixture / "resources/posters"
    posters.mkdir(parents=True)
    colors = ("#35556f", "#935950", "#53715a", "#75688c")
    for kind, geometry in (("movie", "320x480"), ("tv", "320x480"),
                           ("backdrop", "640x360"), ("tv-backdrop", "640x360")):
        for index in range(1, 9):
            color = colors[(index + len(kind)) % len(colors)]
            subprocess.run(["convert", "-size", geometry, f"gradient:{color}-#151619",
                            str(posters / f"{kind}-{index}.jpg")], check=True)
    subprocess.run(["convert", "-size", "320x80", "xc:none", "-fill", "white", "-draw",
                    "roundrectangle 12,12 308,68 12,12", str(posters / "clearlogo-tv-1.png")], check=True)

    # Exercise the real Nimbus helper's first-run XML generation. Populate only
    # fixture paths in its persisted schema, as if selected through Skin Settings.
    profile = PROFILE / "userdata/addon_data/script.frame.nimbus"
    profile.mkdir(parents=True)
    with sqlite3.connect(profile / "cpath_cache.db") as db:
        db.execute("""CREATE TABLE custom_paths (cpath_setting text unique,
                   cpath_path text, cpath_header text, cpath_type text, cpath_label text)""")
        db.executemany("INSERT INTO custom_paths VALUES (?, ?, ?, ?, ?)", (
            ("movie.main_menu", MOVIES, "Movies", "", "Movies"),
            ("tvshow.main_menu", SHOWS, "TV Shows", "", "TV Shows"),
            ("movie.widget.1", MOVIES + "_in_progress", "In Progress", "WidgetListPoster", "In Progress"),
            ("movie.widget.2", SHOWS, "Fixture shows", "WidgetListLandscape", "Fixture shows"),
        ))
    captions = PLAYBACK_FIXTURE.with_suffix(".srt")
    captions.write_text("1\n00:00:02,000 --> 00:00:06,000\nFrame embedded subtitle\n")
    subprocess.run([
        "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "smptebars=size=640x360:rate=24",
        "-f", "lavfi", "-i", "sine=frequency=440", "-f", "lavfi", "-i", "sine=frequency=660",
        "-i", str(captions), "-map", "0:v", "-map", "1:a", "-map", "2:a", "-map", "3:s", "-t", "75",
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", "-c:s", "srt",
        "-metadata:s:a:0", "language=eng", "-metadata:s:a:1", "language=hin",
        "-metadata:s:s:0", "language=eng", str(PLAYBACK_FIXTURE),
    ], check=True)
    captions.unlink()
    external = PLAYBACK_FIXTURE.with_name("frame-external.en.srt")
    external.write_text(
        "1\n00:00:01,000 --> 00:00:45,000\nExternal subtitle added during playback\n\n"
        "2\n00:00:46,000 --> 00:01:10,000\nExternal subtitle second cue\n\n",
        encoding="utf-8",
    )

    second_external = PLAYBACK_FIXTURE.with_name("frame-second-external.en.srt")
    second_external.write_text(
        "1\n00:00:01,000 --> 00:01:10,000\nExternal subtitle added with the OSD closed\n",
        encoding="utf-8",
    )


def rpc(method, **params):
    payload = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
    decoder = json.JSONDecoder()
    with socket.create_connection(("127.0.0.1", 9090), timeout=3) as connection:
        connection.sendall(payload.encode())
        buffer = bytearray()
        position = 0
        while chunk := connection.recv(65536):
            buffer.extend(chunk)
            try:
                incoming = buffer.decode()
            except UnicodeDecodeError:
                continue
            while position < len(incoming):
                while position < len(incoming) and incoming[position].isspace():
                    position += 1
                try:
                    response, position = decoder.raw_decode(incoming, position)
                except json.JSONDecodeError:
                    break
                if response.get("id") != 1:
                    continue
                if "error" in response:
                    raise RuntimeError(f"{method}: {response['error']}")
                return response["result"]
    raise RuntimeError(f"No result for {method}")


def wait_for(description, probe, timeout=25):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        try:
            last = probe()
            if last:
                print(f"PASS: {description}", flush=True)
                return last
        except (OSError, RuntimeError) as exc:
            last = exc
        time.sleep(0.25)
    raise RuntimeError(f"Timed out waiting for {description}; last observation: {last}")


def gui():
    return rpc("GUI.GetProperties", properties=["skin", "currentwindow", "currentcontrol"])


def window_id():
    return gui()["currentwindow"]["id"]


def press(action):
    rpc("Input.ExecuteAction", action=action)


def cpu_snapshot():
    """Read per-thread CPU counters from the one Kodi process in this runner."""
    for process in Path("/proc").glob("[0-9]*"):
        try:
            if (process / "comm").read_text().strip() != "kodi.bin":
                continue
        except OSError:
            continue
        counters = {}
        for task in (process / "task").iterdir():
            try:
                line = (task / "stat").read_text()
                name, fields = line.split("(", 1)[1].rsplit(")", 1)
                fields = fields.split()
                counters[task.name] = (name, int(fields[11]) + int(fields[12]))
            except (OSError, ValueError, IndexError):
                continue
        return counters
    return {}


def render_profile(start, end, before, after, inputs):
    trace = PROFILE / "frame-swaps.tsv"
    rows = [line.split() for line in trace.read_text().splitlines()] if trace.exists() else []
    swaps = [(int(a), int(b), api) for a, b, api in rows if start <= int(a) <= end]
    gaps = [(b[0] - a[0]) / 1e6 for a, b in zip(swaps, swaps[1:])]
    completed = sorted(b for _, b, _ in swaps)
    after_focus = []
    for sent, observed in inputs:
        first = bisect_left(completed, observed)
        if first < len(completed):
            after_focus.append((completed[first] - sent) / 1e6)
    threads = {}
    for ident, (name, ticks) in after.items():
        if ident in before:
            threads[name] = threads.get(name, 0) + ticks - before[ident][1]
    tick_rate = os.sysconf("SC_CLK_TCK")
    heavy = sorted(threads, key=threads.get, reverse=True)[:5]
    return {
        "swap_samples": len(swaps),
        "post_focus_swap_samples": len(after_focus),
        "median_input_to_post_focus_swap_ms": round(statistics.median(after_focus), 2) if after_focus else None,
        "swap_api": sorted({api for _, _, api in swaps}),
        "median_swap_gap_ms": round(statistics.median(gaps), 2) if gaps else None,
        "p95_swap_gap_ms": round(sorted(gaps)[int((len(gaps) - 1) * 0.95)], 2) if gaps else None,
        "p95_swap_call_ms": round(sorted((b - a) / 1e6 for a, b, _ in swaps)[int((len(swaps) - 1) * 0.95)], 2) if swaps else None,
        "swap_gaps_over_33ms": sum(gap > 33.33 for gap in gaps),
        "thread_cpu_ms": {name: round(threads[name] * 1000 / tick_rate) for name in heavy},
    }


def measure_focus(name, field, forward, reverse):
    """Measure action-to-Kodi-focus, and sample Kodi's rolling GUI FPS."""
    fps_field = "System.FPS"
    wait_for(f"{name} has a selected item", lambda: rpc("XBMC.GetInfoLabels", labels=[field])[field])
    delays, fps, inputs = [], [], []
    before = cpu_snapshot()
    profile_start = time.monotonic_ns()
    for action in (forward, reverse) * 12:
        previous = rpc("XBMC.GetInfoLabels", labels=[field])[field]
        start = time.perf_counter()
        sent = time.monotonic_ns()
        press(action)
        while time.perf_counter() - start < 1:
            values = rpc("XBMC.GetInfoLabels", labels=[field, fps_field])
            if values[field] and values[field] != previous:
                inputs.append((sent, time.monotonic_ns()))
                delays.append(round((time.perf_counter() - start) * 1000, 1))
                try:
                    value = float(values[fps_field])
                    if value > 0:
                        fps.append(value)
                except ValueError:
                    pass
                break
            time.sleep(0.005)
        time.sleep(0.12)
    profile_end = time.monotonic_ns()
    after = cpu_snapshot()
    METRICS[name] = {
        "profile": render_profile(profile_start, profile_end, before, after, inputs),
        "sample_count": len(delays),
        "timeouts": 24 - len(delays),
        "median_focus_ms": statistics.median(delays) if delays else None,
        "p95_focus_ms": sorted(delays)[int((len(delays) - 1) * 0.95)] if delays else None,
        "median_reported_fps": statistics.median(fps) if fps else None,
    }


def measure_addon_browser():
    rpc("GUI.ActivateWindow", window="addonbrowser", parameters=["addons://user/"])
    wait_for("Add-on Browser is open", lambda: window_id() == 10040)
    measure_focus("addon_browser", "Container.ListItem.Label", "down", "up")


def screenshot(name):
    # Kodi exposes the new window and focus before its fade completes.
    time.sleep(0.65)
    subprocess.run(["import", "-window", "root", str(ARTIFACTS / f"{name}.png")], check=True)


def verified_resume_bar(name):
    width, top = 236, 398
    image = subprocess.check_output([
        "convert", str(ARTIFACTS / f"{name}.png"),
        "-crop", f"{width}x45+72+{top}", "+repage", "-depth", "8", "rgb:-",
    ])
    stride = width * 3
    # Include antialiased edges in the green-biased default accent.
    rows = (image[i:i + stride] for i in range(0, len(image), stride))
    spans = [
        sum(green > 155 and green > red + 35 and green > blue + 16
            for red, green, blue in zip(row[::3], row[1::3], row[2::3]))
        for row in rows
    ]
    highest = max(spans)
    position = next((index for index, span in enumerate(spans) if span >= highest - 1), 0) + top
    percent = "ListItem.PercentPlayed"
    expected = width * int(rpc("XBMC.GetInfoLabels", labels=[percent])[percent]) / 100
    if abs(expected - highest) > 5:
        raise RuntimeError(f"Resume fill painted {highest}px, expected {expected:.1f}px")
    if not 416 <= position <= 423:
        raise RuntimeError(f"Resume bar left its fixed row at y={position}")
    return position


def has_focus(container):
    condition = f"Control.HasFocus({container})"
    return rpc("XBMC.GetInfoBooleans", booleans=[condition])[condition]


def focused_card(container, prefix):
    if not has_focus(container):
        return False
    field = f"Container({container}).ListItem.Label"
    return rpc("XBMC.GetInfoLabels", labels=[field])[field].startswith(prefix)


def verify_home(has_track_picker, redesigned, polished, loading_marker, check_landscape_end,
                hero_progress, episode_status, stable_hero, settings_batch):
    wait_for("Kodi JSON-RPC is ready", lambda: rpc("JSONRPC.Ping") == "pong", timeout=100)
    for name in DEPENDENCIES:
        rpc("Addons.SetAddonEnabled", addonid=f"script.module.{name}", enabled=True)
    for addon_id in ("plugin.video.pov", "script.frame.nimbus", "skin.frame"):
        rpc("Addons.SetAddonEnabled", addonid=addon_id, enabled=True)
    for directory in (MOVIES, SHOWS):
        files = rpc("Files.GetDirectory", directory=directory, media="files")["files"]
        if len(files) != 8:
            raise RuntimeError(f"Expected eight fixture items in {directory}, received {len(files)}")
    rpc("Settings.SetSettingValue", setting="lookandfeel.skin", value="skin.frame")

    def keep_skin_confirmation():
        state = gui()
        if state["skin"]["id"] == "skin.frame" and state["currentwindow"]["id"] == 10100:
            return state["currentcontrol"]["label"].strip().lower()

    # The welcome window can appear briefly before Kodi's confirmation overlays
    # it. A Select during that transition can choose the default No button.
    choice = wait_for("Kodi opens the Keep Skin confirmation", keep_skin_confirmation, timeout=30)
    if choice == "no":
        press("left")
    wait_for("Keep Skin confirmation focuses Yes", lambda: keep_skin_confirmation() == "yes", timeout=5)
    press("select")
    wait_for("Nimbus welcome opens after keeping Frame", lambda: window_id() == 11112)
    press("select")

    if settings_batch:
        rpc("Files.GetDirectory", directory="plugin://plugin.video.pov/?action=check_skin_textures", media="files")
        texture_check = "Window(Home).Property(FrameTest.bundleTextures)"
        assert rpc("XBMC.GetInfoLabels", labels=[texture_check])[texture_check] == "ok"
        print("PASS: Kodi resolves the packed Frame textures and existing subtitle icons", flush=True)

    settings = PROFILE / "addons/skin.frame/xml/script-nimbus-widget_movies.xml"
    setup_confirmation_dismissed = False
    def populated_home():
        nonlocal setup_confirmation_dismissed
        state = gui()
        if (not setup_confirmation_dismissed and state["currentwindow"]["id"] == 12002
                and state["currentcontrol"]["label"].strip().lower() == "ok"):
            setup_confirmation_dismissed = True
            press("select")
            return False
        field = "Container(9000).ListItem.Property(id)"
        return (state["skin"]["id"] == "skin.frame" and state["currentwindow"]["id"] == 10000
                and settings.is_file() and "Fixture shows" in settings.read_text()
                and rpc("XBMC.GetInfoLabels", labels=[field])[field] == "movies")

    wait_for("stock helper creates the configured widget rows and Home opens", populated_home, timeout=70)
    if polished:
        # Force a new directory request even when Kodi retains an in-memory
        # cache for the original widget path across ReloadSkin.
        if loading_marker is None:
            profile = PROFILE / "userdata/addon_data/script.frame.nimbus"
            with sqlite3.connect(profile / "cpath_cache.db") as db:
                db.execute("UPDATE custom_paths SET cpath_path = ? WHERE cpath_setting = ?",
                           (MOVIES + "_in_progress&frame_loading_test=1", "movie.widget.1"))
        menu = settings.with_name("script-nimbus-main_menu_movies.xml")
        for generated in settings.parent.glob("script-nimbus-*.xml"):
            generated.unlink()
        rpc("Files.GetDirectory", directory="plugin://plugin.video.pov/?action=reload_frame_without_version", media="files")
        if loading_marker is None:
            pending = "Window(Home).Property(FrameFixtureWidgetPending)"
            wait_for("The test provider begins the uncached widget request",
                     lambda: rpc("XBMC.GetInfoLabels", labels=[pending])[pending] == "1", timeout=25)
            time.sleep(0.5)
            screenshot("home-poster-loading")
            wait_for("The poster provider finishes loading",
                     lambda: rpc("XBMC.GetInfoLabels", labels=[pending])[pending] == "")
        wait_for("Cold-start recovery restores generated XML from stored profile widgets",
                 lambda: menu.is_file() and settings.is_file() and "Fixture shows" in settings.read_text(),
                 timeout=30)
        wait_for("After recovery, the configured Movies menu returns",
                 lambda: rpc("XBMC.GetInfoLabels", labels=["Container(9000).ListItem.Property(id)"]) ==
                 {"Container(9000).ListItem.Property(id)": "movies"})
    feature = "Control.IsVisible(8980)"
    wait_for("Home renders the featured title panel",
             lambda: rpc("XBMC.GetInfoBooleans", booleans=[feature])[feature])
    screenshot("home-feature")
    press("right")
    wait_for("Right from the side menu focuses the first movie card",
             lambda: focused_card(19011, "The Shawshank Redemption"))
    panel = f"Control.IsVisible({8940 if settings_batch else 8985})"
    wait_for("the side menu hides while browsing cards",
             lambda: not rpc("XBMC.GetInfoBooleans", booleans=[panel])[panel])
    rating = f"Control.GetLabel({8991 if redesigned else 8984})"
    wait_for("the focused title's Kodi rating is present in the hero",
             lambda: "8.4" in rpc("XBMC.GetInfoLabels", labels=[rating])[rating])
    fanart = "Control.IsVisible(8983)"
    wait_for("the focused movie's fanart is shown in the hero",
             lambda: rpc("XBMC.GetInfoBooleans", booleans=[fanart])[fanart])
    if hero_progress:
        progress, percent = "Control.GetLabel(8942)", "ListItem.PercentPlayed"
        bar = "Control.IsVisible(8941)"
        wait_for("A resume bar and the selected movie’s percentage appear in the hero",
                 lambda: rpc("XBMC.GetInfoBooleans", booleans=[bar])[bar]
                 and (values := rpc("XBMC.GetInfoLabels", labels=[progress, percent]))[progress]
                     == f"{values[percent]}% watched")
    screenshot("home-first-widget")
    if hero_progress:
        first_y = verified_resume_bar("home-first-widget")
        rpc("Files.GetDirectory", directory="plugin://plugin.video.pov/?action=hide_hero_ratings", media="files")
        ratings = "Control.IsVisible(8984)"
        wait_for("Disabling ratings hides the entire ratings row",
                 lambda: not rpc("XBMC.GetInfoBooleans", booleans=[ratings])[ratings])
        screenshot("home-progress-no-ratings")
        if abs(verified_resume_bar("home-progress-no-ratings") - first_y) > 1:
            raise RuntimeError("Movie progress moved vertically when ratings were hidden")
        rpc("Files.GetDirectory", directory="plugin://plugin.video.pov/?action=restore_hero_ratings", media="files")
        wait_for("Restoring ratings shows the ratings row again",
                 lambda: rpc("XBMC.GetInfoBooleans", booleans=[ratings])[ratings])
    if stable_hero:
        displayed = "Window(Home).Property(FrameHeroArt)"
        art = "ListItem.Art(fanart)"
        initial = wait_for("The first poster's artwork reaches the Home hero", lambda: (
            current[displayed] if (current := rpc("XBMC.GetInfoLabels", labels=[displayed, art]))[displayed]
            and current[displayed] == current[art] else None
        ))
        press("right")
        press("right")
        immediate = rpc("XBMC.GetInfoLabels", labels=[displayed])[displayed]
        if immediate != initial:
            raise RuntimeError("Home replaced the hero artwork during rapid navigation")
        wait_for("Hero changes to the final poster's artwork after focus settles", lambda: (
            focused_card(19011, "Interstellar")
            and (current := rpc("XBMC.GetInfoLabels", labels=[displayed, art]))[displayed] != initial
            and current[displayed] == current[art]
        ))
        press("left")
        press("left")
        wait_for("Return to the first poster before profiling", lambda: focused_card(19011, "The Shawshank Redemption"))
    measure_focus("home_poster", "Container(19011).ListItem.Label", "right", "left")
    press("right")
    wait_for("Right moves to a second movie card", lambda: focused_card(19011, "The Dark Knight"))
    if has_track_picker:
        missing_rt, rt_badge = "Control.GetLabel(8992)", "Control.IsVisible(8972)"
        if polished:
            rpc("Files.GetDirectory", directory="plugin://plugin.video.pov/?action=begin_ratings", media="files")
            if loading_marker:
                wait_for("Pending Rotten Tomatoes rating shows its static marker",
                         lambda: rpc("XBMC.GetInfoBooleans", booleans=[rt_badge])[rt_badge]
                         and rpc("XBMC.GetInfoLabels", labels=[missing_rt])[missing_rt] == loading_marker)
            else:
                rt_slot = "Control.IsVisible(8962)"
                wait_for("Pending Rotten Tomatoes rating stays out of the rating rail",
                         lambda: not rpc("XBMC.GetInfoBooleans", booleans=[rt_slot])[rt_slot])
        rpc("Files.GetDirectory", directory="plugin://plugin.video.pov/?action=hold_ratings", media="files")
        if redesigned:
            if polished:
                digital_date = "Control.GetLabel(8999)"
                rt_slot = "Control.IsVisible(8962)"
                wait_for("Completed result hides the missing provider's slot",
                         lambda: not rpc("XBMC.GetInfoBooleans", booleans=[rt_slot])[rt_slot])
                wait_for("Nimbus Smart Status shows the selected movie's digital release date",
                         lambda: "Recently released digitally" in rpc("XBMC.GetInfoLabels", labels=[digital_date])[digital_date]
                         and "20 Nov 2026" in rpc("XBMC.GetInfoLabels", labels=[digital_date])[digital_date])
                if hero_progress:
                    trakt, shown = "Control.GetLabel(8993)", "Control.IsVisible(8963)"
                    wait_for("The user-selected Trakt rating appears even when Rotten Tomatoes is missing",
                             lambda: rpc("XBMC.GetInfoBooleans", booleans=[shown])[shown]
                             and rpc("XBMC.GetInfoLabels", labels=[trakt])[trakt] == "8.7")
                screenshot("home-smart-status")
                if hero_progress:
                    verified_resume_bar("home-smart-status")
            else:
                wait_for("Rotten Tomatoes icon stays visible with a dash when its score is missing",
                         lambda: rpc("XBMC.GetInfoBooleans", booleans=[rt_badge])[rt_badge]
                         and rpc("XBMC.GetInfoLabels", labels=[missing_rt])[missing_rt] == "—")
            slot = "Control.GetLabel(8991)"
            wait_for("IMDb stays on the focused item's native score instead of switching to the delayed response",
                     lambda: rpc("XBMC.GetInfoLabels", labels=[slot])[slot] in {"9", "9.0"})
            press("left")
            wait_for("The same rating slot updates to the previous title immediately",
                     lambda: focused_card(19011, "The Shawshank Redemption")
                     and "8.4" in rpc("XBMC.GetInfoLabels", labels=[slot])[slot])
        else:
            fallback = "Control.IsVisible(8984)"
            wait_for("Enriched ratings are shown only for their matching title",
                     lambda: not rpc("XBMC.GetInfoBooleans", booleans=[fallback])[fallback])
            press("left")
            wait_for("Previous title uses its own rating even while the old response remains",
                     lambda: focused_card(19011, "The Shawshank Redemption")
                     and rpc("XBMC.GetInfoBooleans", booleans=[fallback])[fallback]
                     and "8.4" in rpc("XBMC.GetInfoLabels", labels=[rating])[rating])
        press("right")
        wait_for("Return to the second title", lambda: focused_card(19011, "The Dark Knight"))
    press("info")
    wait_for("Kodi opens the selected movie's title details", lambda: window_id() == 12003)
    title = "Control.IsVisible(8982)"
    wait_for("the title details screen renders the movie title",
             lambda: rpc("XBMC.GetInfoBooleans", booleans=[title])[title])
    screenshot("title-details")
    press("back")
    wait_for("closing title details restores the selected movie card",
             lambda: window_id() == 10000 and focused_card(19011, "The Dark Knight"))
    press("down")
    wait_for("Down focuses the second widget row", lambda: focused_card(19012, "Breaking Bad"))
    wait_for("a title without fanart keeps its hero text and uses a neutral background", lambda: (
        rpc("XBMC.GetInfoBooleans", booleans=[feature, fanart]) == {feature: True, fanart: False}
    ))
    if episode_status:
        next_up, watched = "Control.GetLabel(8943)", "Control.GetLabel(8944)"
        wait_for("The TV hero shows next episode and watched count from the focused item",
                 lambda: rpc("XBMC.GetInfoLabels", labels=[next_up, watched])
                     == {next_up: "Next up · S2 E4", watched: "10 of 62 episodes watched"})
    screenshot("home-second-widget")
    measure_focus("home_landscape", "Container(19012).ListItem.Label", "right", "left")
    if check_landscape_end:
        titles = ("Breaking Bad", "Dark", "Severance", "The Last of Us", "The Bear",
                  "Sherlock", "Game of Thrones", "Succession")
        for title in titles[1:]:
            press("right")
            wait_for(f"Landscape row focuses {title}", lambda: focused_card(19012, title))
        position = "Container(19012).Position"
        assert int(rpc("XBMC.GetInfoLabels", labels=[position])[position]) <= 3, "Last card is clipped"
        screenshot("home-landscape-last-card")
        for title in titles[-2::-1]:
            press("left")
            wait_for(f"Landscape row focuses {title}", lambda: focused_card(19012, title))
    press("contextmenu")
    wait_for("context action opens Kodi's context menu", lambda: window_id() == 10106)
    screenshot("home-context-menu")
    press("back")
    wait_for("closing context menu restores card focus",
             lambda: window_id() == 10000 and focused_card(19012, "Breaking Bad"))


def verify_search_and_settings(redesigned, polished, provider_recovery, episode_status,
                               recent_search, row_loading, faster_search_preview, settings_batch):
    press("back")
    wait_for("Home side menu regains focus", lambda: has_focus(9000))
    press("up")
    wait_for("Home shortcuts receive focus", lambda: any(has_focus(control) for control in (801, 802, 803)))
    for _ in range(2):
        if has_focus(803):
            break
        press("right")
        time.sleep(0.15)
    wait_for("Home Search shortcut is focused", lambda: has_focus(803))
    field = "Skin.String(current_search_provider)"
    saved_provider = rpc("XBMC.GetInfoLabels", labels=[field])[field]
    press("select")
    wait_for("Search opens from Home", lambda: window_id() == 11121)
    search_button = 8090 if recent_search else 802
    wait_for("new-search button is focused", lambda: has_focus(search_button))
    screenshot("search")
    using_fallback = settings_batch and saved_provider != "3"
    fallback = "Control.GetLabel(8896)"
    if using_fallback:
        wait_for("Search discloses the enabled POV fallback",
                 lambda: "Using POV" in rpc("XBMC.GetInfoLabels", labels=[fallback])[fallback])
        assert rpc("XBMC.GetInfoLabels", labels=[field])[field] == saved_provider
    elif provider_recovery:
        wait_for("Opening Search automatically picks the enabled POV fixture",
                 lambda: rpc("XBMC.GetInfoLabels", labels=[field])[field] == "3")
    if not recent_search:
        press("left")
        wait_for("search provider selector is focused", lambda: has_focus(801))
        for expected in (("3",) if provider_recovery else ("1", "3")):
            press("select")
            wait_for(f"provider cycles to {expected}", lambda: rpc("XBMC.GetInfoLabels", labels=[field])[field] == expected)
        press("right")
        wait_for("search button regains focus", lambda: has_focus(search_button))
    movie, show = (f"Container({control}).ListItem.Label" for control in (19011, 19012))

    def focus_movie_results():
        if has_focus(19011):
            return True
        press("down")
        return False

    if row_loading:
        press("select")
        wait_for("Search opens the keyboard for the poster-navigation fixture", lambda: window_id() == 10103)
        rpc("Input.SendText", text="Frame audit", done=True)
        wait_for("Search loads three movie posters", lambda: (
            rpc("XBMC.GetInfoLabels", labels=["Container(19011).NumItems"])["Container(19011).NumItems"] == "3"
        ))
        wait_for("Down reaches the three-movie row", focus_movie_results)
        if faster_search_preview:
            art = "Window(Home).Property(FrameSearchArt)"
            candidate = "Control.GetLabel(8895)"
            first = wait_for("The first Search poster's fanart is committed", lambda: (
                labels[art] if (labels := rpc("XBMC.GetInfoLabels", labels=[art, candidate]))[art]
                and labels[art] == labels[candidate] else None
            ))
            press("right")
            press("right")
            if rpc("XBMC.GetInfoLabels", labels=[art])[art] != first:
                raise RuntimeError("Search replaced the fanart before remote focus settled")
            wait_for("Search commits the final fanart after rapid navigation", lambda: (
                focused_card(19011, "Interstellar")
                and (labels := rpc("XBMC.GetInfoLabels", labels=[art, candidate]))[art] != first
                and labels[art] == labels[candidate] and bool(labels[art])
            ))
            press("left")
            press("left")
        wait_for("The first movie is focused before Search profiling",
                 lambda: focused_card(19011, "The Shawshank Redemption"))
        measure_focus("search_poster", movie, "right", "left")

        rpc("Files.GetDirectory", directory="plugin://plugin.video.pov/?action=focus_search_bar", media="files")
        wait_for("Search bar receives focus for the next query", lambda: has_focus(search_button))
    press("select")
    wait_for("Search opens Kodi's keyboard", lambda: window_id() == 10103)
    screenshot("search-keyboard")
    rpc("Input.SendText", text="Dark", done=True)

    if row_loading:
        wait_for("Movie results are available while TV results are still loading", lambda: (
            rpc("XBMC.GetInfoLabels", labels=[movie])[movie] == "The Dark Knight"
            and rpc("XBMC.GetInfoBooleans", booleans=["Container(19012).IsUpdating"])["Container(19012).IsUpdating"]
        ))
        wait_for("Down reaches the ready movie results", focus_movie_results, timeout=4)
        wait_for("Search preview is visible before the TV request completes", lambda: all(
            rpc("XBMC.GetInfoBooleans", booleans=["Control.IsVisible(8890)", "Container(19012).IsUpdating"]).values()
        ), timeout=4)
    if faster_search_preview:
        native = "Control.GetLabel(8991)"
        visible = "Control.IsVisible(8991)"
        wait_for("Search displays native IMDb before MDbList is configured", lambda: (
            not rpc("XBMC.GetInfoLabels", labels=["Skin.String(mdblist_api_key)"])["Skin.String(mdblist_api_key)"]
            and rpc("XBMC.GetInfoLabels", labels=[native])[native] in {"9", "9.0"}
            and rpc("XBMC.GetInfoBooleans", booleans=[visible])[visible]
        ), timeout=4)
    wait_for("POV fixture search renders matching movies and TV shows", lambda: (
        window_id() == 11121 and rpc("XBMC.GetInfoLabels", labels=[movie, show]) == {
            movie: "The Dark Knight", show: "Dark",
        }
    ))
    if redesigned:
        wait_for("Down from search controls focuses the movie results", focus_movie_results)
        year = "ListItem.Year" if recent_search else "Control.GetLabel(8892)"
        details = ["Control.IsVisible(8892)", "Control.IsVisible(8893)"]
        wait_for("Search shows the movie's release year and description panel",
                 lambda: "2008" in rpc("XBMC.GetInfoLabels", labels=[year])[year]
                 and all(rpc("XBMC.GetInfoBooleans", booleans=details).values()))
        if using_fallback:
            assert "Using POV" in rpc("XBMC.GetInfoLabels", labels=[fallback])[fallback]
        if polished:
            if recent_search:
                rpc("Files.GetDirectory", directory="plugin://plugin.video.pov/?action=hold_search_ratings", media="files")
            rating = "Control.GetLabel(8991)"
            wait_for("Search details show the focused movie's IMDb rating",
                     lambda: rpc("XBMC.GetInfoLabels", labels=[rating])[rating] in {"9", "9.0"})
            percentage = "Control.GetLabel(8992)"
            wait_for("Search returns a full three-digit Rotten Tomatoes percentage",
                     lambda: rpc("XBMC.GetInfoLabels", labels=[percentage])[percentage] == "100%")
        press("down")
        wait_for("Moving to TV results shows that title's release year",
                 lambda: has_focus(19012) and "2017" in rpc("XBMC.GetInfoLabels", labels=[year])[year])
        if polished:
            shelves = ["Control.IsVisible(19011)", "Control.IsVisible(19012)"]
            resume = "Container(19011).ListItem.PercentPlayed"
            wait_for("TV focus keeps both shelves displayed, with movie resume metadata",
                     lambda: all(rpc("XBMC.GetInfoBooleans", booleans=shelves).values())
                     and int(rpc("XBMC.GetInfoLabels", labels=[resume])[resume] or 0) > 0)
        if episode_status:
            watched = "Control.GetLabel(8944)"
            wait_for("Search details show the watched count without an unknown total",
                     lambda: rpc("XBMC.GetInfoLabels", labels=[watched])[watched] == "1 episode watched")
        screenshot("search-tv-result-details")
        press("up")
        wait_for("Returning to movies restores the movie details", lambda: has_focus(19011))
    screenshot("search-results")

    rpc("GUI.ActivateWindow", window="skinsettings")
    wait_for("Skin Settings opens and the category list is focused", lambda: window_id() == 10035 and has_focus(9000))
    screenshot("skin-settings")
    measure_focus("skin_settings", "Container(9000).ListItem.Label", "down", "up")


def verify_source_picker():
    rpc("Player.Open", item={"file": "plugin://plugin.video.pov/?action=source_picker"})
    wait_for("Kodi opens the simulated source list", lambda: window_id() == 12000 and has_focus(3))
    measure_focus("source_picker", "Container(3).ListItem.Label", "down", "up")
    for index in range(2, 5):
        press("down")
        field = "Container(3).ListItem.Label"
        wait_for(f"Source focus moves to row {index}",
                 lambda: rpc("XBMC.GetInfoLabels", labels=[field])[field].startswith(f"Source {index:02d}"))
    screenshot("source-picker")
    press("select")
    prop = "Window(Home).Property(FrameSourceFixtureSelection)"
    wait_for("The source picker returns the selected result",
             lambda: rpc("XBMC.GetInfoLabels", labels=[prop])[prop] == "3")


def verify_playback_osd(has_track_picker, late_subtitles=False, focus_active_subtitle=False,
                        event_subtitle_refresh=False):
    rpc("Player.Open", item={"file": str(PLAYBACK_FIXTURE)})
    wait_for("Kodi starts the local video fixture", lambda: window_id() == 12005 and rpc("Player.GetActivePlayers"))
    rpc("Input.ShowOSD")
    wait_for("playback controls appear and Play/Pause receives focus",
             lambda: window_id() == 12901 and has_focus(703))
    screenshot("playback-osd")
    player = next(item["playerid"] for item in rpc("Player.GetActivePlayers") if item["type"] == "video")
    press("select")
    wait_for("Play/Pause pauses the video", lambda: rpc("Player.GetProperties", playerid=player, properties=["speed"])["speed"] == 0)
    press("select")
    wait_for("Play/Pause resumes the video", lambda: rpc("Player.GetProperties", playerid=player, properties=["speed"])["speed"] == 1)
    if not has_track_picker:
        press("right")
        wait_for("OSD focus moves to Stop", lambda: has_focus(704))
        return
    press("right")
    wait_for("OSD focus moves to Forward", lambda: has_focus(705))
    press("right")
    wait_for("OSD focus moves to Stop", lambda: has_focus(704))
    # Traverse the native control groups to the audio utility.
    def move_to_audio():
        if has_focus(708):
            return True
        press("right")
        return False

    wait_for("Audio button can receive remote focus", move_to_audio, timeout=8)
    audio_count = "Container(8708).NumItems"
    wait_for("Hovering Audio lists both embedded tracks",
             lambda: rpc("XBMC.GetInfoLabels", labels=[audio_count])[audio_count] == "2")
    screenshot("playback-audio-tracks")
    press("up")
    wait_for("Up enters the audio selector", lambda: has_focus(8708))
    press("down")
    press("select")
    wait_for("Selecting the second track switches audio",
             lambda: rpc("Player.GetProperties", playerid=player,
                         properties=["currentaudiostream"])["currentaudiostream"]["index"] == 1)
    wait_for("Audio selector stays focused after selection", lambda: has_focus(8708))
    press("back")
    wait_for("Back returns to the audio button", lambda: has_focus(708))
    press("right")
    wait_for("Subtitle button can receive remote focus", lambda: has_focus(709))
    sub_count = "Container(8709).NumItems"
    wait_for("Subtitles preview lists Off and the embedded track",
             lambda: rpc("XBMC.GetInfoLabels", labels=[sub_count])[sub_count] == "2")
    screenshot("playback-subtitle-tracks")
    press("up")
    wait_for("Up enters the subtitle selector", lambda: has_focus(8709))
    press("down")
    press("select")
    wait_for("Selecting the embedded subtitle enables it",
             lambda: rpc("Player.GetProperties", playerid=player,
                         properties=["subtitleenabled"])["subtitleenabled"])
    wait_for("Subtitle selector stays focused after selection", lambda: has_focus(8709))
    selected = "Container(8709).ListItem.Property(FrameTrackIndex)"
    if rpc("XBMC.GetInfoLabels", labels=[selected])[selected] != "off":
        press("up")
    wait_for("The Off row is focused before selecting",
             lambda: rpc("XBMC.GetInfoLabels", labels=[selected])[selected] == "off")
    press("select")
    wait_for("Off disables subtitles",
             lambda: not rpc("Player.GetProperties", playerid=player,
                             properties=["subtitleenabled"])["subtitleenabled"])
    press("back")
    wait_for("Back exits the subtitle picker", lambda: has_focus(709))
    if late_subtitles:
        press("up")
        wait_for("CC list is open before the external subtitle arrives", lambda: has_focus(8709))
        position = rpc("XBMC.GetInfoLabels", labels=[selected])[selected]
        rpc("Player.AddSubtitle", playerid=player, subtitle="special://userdata/frame-external.en.srt")
        fields = ["subtitles", "currentsubtitle", "subtitleenabled"]

        def downloaded_subtitle_index():
            state = rpc("Player.GetProperties", playerid=player, properties=fields)
            if len(state["subtitles"]) == 2 and state["subtitleenabled"]:
                index = (state["currentsubtitle"] or {}).get("index")
                if index is not None and index != 0:
                    return str(index)
            return None

        active = wait_for("Kodi loads and selects the late subtitle", downloaded_subtitle_index)
        active_label = "Window(VideoOSD).Property(FrameActiveTrack.subtitle)"
        wait_for("The open CC list adds the external subtitle and marks it active",
                 lambda: rpc("XBMC.GetInfoLabels", labels=[sub_count, active_label]) ==
                 {sub_count: "3", active_label: active})
        wait_for("Refreshing the CC list preserves the highlighted row",
                 lambda: has_focus(8709) and rpc("XBMC.GetInfoLabels", labels=[selected])[selected] == position)
        screenshot("playback-late-subtitle")
        press("back")
        wait_for("Back returns to CC after the late subtitle arrives", lambda: has_focus(709))
        if focus_active_subtitle:
            press("up")
            wait_for("Opening CC focuses the active external subtitle", lambda: (
                has_focus(8709) and rpc("XBMC.GetInfoLabels", labels=[selected])[selected] == active
            ))
            press("back")
            wait_for("Back returns to CC after viewing the selected track", lambda: has_focus(709))
        press("back")
        wait_for("OSD closes", lambda: window_id() == 12005)
        if event_subtitle_refresh:
            revision = "Window(Home).Property(FrameTrackRevision.subtitle)"
            def get_revision():
                return rpc("XBMC.GetInfoLabels", labels=[revision])[revision]

            previous_revision = get_revision()
            previous_active = active
            rpc("Player.AddSubtitle", playerid=player,
                subtitle="special://userdata/frame-second-external.en.srt")
            wait_for("The subtitle event invalidates CC even while the OSD is closed",
                     lambda: get_revision() not in ("", previous_revision))
            state = rpc("Player.GetProperties", playerid=player, properties=fields)
            assert len(state["subtitles"]) == 3 and state["subtitleenabled"]
            active = str(state["currentsubtitle"]["index"])
            assert active not in ("0", "None", previous_active)
            expected_count = "4"
        else:
            expected_count = "3"
        rpc("Input.ShowOSD")
        wait_for("OSD reopens", lambda: window_id() == 12901)

        def move_to_cc():
            if has_focus(709):
                return True
            press("right")
            return False

        wait_for("CC receives focus after reopening the OSD", move_to_cc, timeout=8)
        wait_for("The reopened CC list retains the external subtitle and active tick",
                 lambda: rpc("XBMC.GetInfoLabels", labels=[sub_count, active_label]) ==
                 {sub_count: expected_count, active_label: active})
    if event_subtitle_refresh:
        revision_before_hover = get_revision()
        press("right")
        wait_for("Settings follows CC", lambda: has_focus(716))
        press("left")
        wait_for("CC receives focus again", lambda: has_focus(709))
        time.sleep(0.35)
        if get_revision() != revision_before_hover:
            raise RuntimeError("Passing over CC unexpectedly refreshed the subtitle directory")
    press("right")
    wait_for("Settings follows CC in the three-button row", lambda: has_focus(716))
    screenshot("playback-settings-focus")



def run_gui(packages, has_track_picker=True, redesigned=True, polished=True, loading_marker=None, provider_recovery=True, check_landscape_end=True, hero_progress=True, episode_status=False, recent_search=False, late_subtitles=False, refined_navigation=False, event_subtitle_refresh=False, faster_search_preview=False, settings_batch=False):
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    stage_profile(packages)
    trace_library = ARTIFACTS / "frame-swap-trace.so"
    subprocess.run(["cc", "-shared", "-fPIC", "-O2", "-Wall", "-Wextra",
                    str(ROOT / "tools/frame_swap_trace.c"), "-ldl", "-o", str(trace_library)], check=True)
    with (ARTIFACTS / "kodi-console.log").open("w") as console:
        kodi = subprocess.Popen(["flatpak", "run", "--user",
                                 f"--filesystem={trace_library.parent}:ro",
                                 f"--env=LD_PRELOAD={trace_library}",
                                 "tv.kodi.Kodi//beta", "--standalone", "--windowing=x11"],
                                stdout=console, stderr=subprocess.STDOUT)
        try:
            verify_home(has_track_picker, redesigned, polished, loading_marker, check_landscape_end,
                        hero_progress, episode_status, refined_navigation, settings_batch)
            verify_search_and_settings(redesigned, polished, provider_recovery, episode_status, recent_search,
                                       refined_navigation, faster_search_preview, settings_batch)
            measure_addon_browser()
            verify_source_picker()
            verify_playback_osd(has_track_picker, late_subtitles, refined_navigation, event_subtitle_refresh)
            (ARTIFACTS / "performance.json").write_text(json.dumps(METRICS, indent=2) + "\n")
        except Exception:
            try:
                print(f"Final Kodi GUI state: {gui()}", flush=True)
            except (OSError, RuntimeError) as exc:
                print(f"Could not read final Kodi GUI state: {exc}", flush=True)
            subprocess.run(["import", "-window", "root", str(ARTIFACTS / "failure.png")], check=False)
            raise
        finally:
            subprocess.run(["flatpak", "kill", "tv.kodi.Kodi"], check=False)
            if kodi.poll() is None:
                kodi.terminate()
                kodi.wait(timeout=10)
            log = PROFILE / "temp/kodi.log"
            if log.is_file():
                shutil.copy2(log, ARTIFACTS / "kodi.log")
            trace = PROFILE / "frame-swaps.tsv"
            if trace.is_file():
                shutil.copy2(trace, ARTIFACTS / trace.name)
            trace_library.unlink(missing_ok=True)


def run_baseline():
    global ARTIFACTS
    # Give the historical comparison the same fixtures and a clean Kodi profile.
    with tempfile.TemporaryDirectory(prefix="frame-baseline-") as workspace:
        baseline = Path(workspace)
        subprocess.run(["git", "fetch", "--no-tags", "--depth=1", "origin", BASELINE], cwd=ROOT, check=True)
        archive = subprocess.check_output(["git", "archive", BASELINE, "tools"], cwd=ROOT)
        subprocess.run(["tar", "-xf", "-", "-C", workspace], input=archive, check=True)
        packages = baseline / "packages"
        subprocess.run(["python3", str(baseline / "tools/build_frame.py"), "--output", str(packages)], check=True)
        shutil.move(PROFILE, baseline / "candidate-profile")
        ARTIFACTS = ARTIFACTS / "baseline-0.1.128"
        METRICS.clear()
        run_gui(packages, hero_progress=False, episode_status=True, recent_search=True,
                late_subtitles=True, refined_navigation=True, event_subtitle_refresh=True)


def main():
    run_gui(ROOT / "dist/frame", hero_progress=False, episode_status=True, recent_search=True,
            late_subtitles=True, refined_navigation=True, event_subtitle_refresh=True,
            faster_search_preview=True, settings_batch=True)
    if os.environ.get("GITHUB_ACTIONS") != "true":
        return

    # The candidate must pass every GUI check above. An older build may fail
    # those same checks, which makes its timings unavailable without rejecting
    # an otherwise passing candidate.
    baseline_failure = ARTIFACTS / "baseline-failure.txt"
    try:
        run_baseline()
    except (AssertionError, OSError, RuntimeError, subprocess.SubprocessError) as error:
        message = f"Historical Kodi benchmark unavailable: {type(error).__name__}: {error}"
        baseline_failure.write_text(message + "\n", encoding="utf-8")
        print(f"::warning::{message}", flush=True)


if __name__ == "__main__":
    main()
