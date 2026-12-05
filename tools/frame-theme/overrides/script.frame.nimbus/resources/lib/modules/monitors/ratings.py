import xbmc
import xbmcgui
from collections import OrderedDict
from threading import Thread, Lock
from time import monotonic
import re
from typing import Optional, Tuple, Dict, Any
from ..config import *
from ..databases import RatingsDatabase
from ..apis import MDbListClient, TMDbClient


class RatingsMonitor:
    """Monitors and manages media ratings."""

    def __init__(self, database: RatingsDatabase, home_window: xbmcgui.Window):
        self.database = database
        self.home_window = home_window
        self.get_infolabel = xbmc.getInfoLabel
        self.get_property = self.home_window.getProperty
        self.set_property = self.home_window.setProperty
        self.clear_property = self.home_window.clearProperty

        # State tracking
        self.last_set_id = None
        self.last_trailer_id = None
        self._ratings_in_flight = set()
        self._rating_lock = Lock()
        self._mdblist_key = None
        self._idle_mdblist_clients = []
        self._closed = False
        self._frame_display_lock = Lock()
        self._frame_displayed = None
        self._cache_generation = database.cache_generation()
        self._cache_signal = self.get_property("FrameRatingsCacheGeneration")
        self._frame_recent = OrderedDict()
        self._ratings_cache = OrderedDict()
        self._frame_selection = None
        self._frame_selected_at = 0.0
        self._request_seq = 0
        self._pending_selection = None
        self._pending_seq = None

    def process_current_item(self) -> None:
        """Process the current media item."""
        signal = self.get_property("FrameRatingsCacheGeneration")
        if signal != self._cache_signal:
            generation = self.database.cache_generation()
            with self._frame_display_lock:
                self._cache_generation = generation
                self._cache_signal = signal
                self._ratings_cache.clear()
                self._frame_recent.clear()
                self._frame_displayed = None
            self._frame_selection = None
            self.last_set_id = None
        selection = self._selected_rating_item()
        if selection != self._frame_selection:
            self._frame_selection = selection
            self._frame_selected_at = monotonic()
            self._clear_pending_selection()
        if self._restore_recent_ratings(selection):
            self._clear_pending_selection(selection)
            return
        if self._frame_displayed is not None and self._frame_displayed == (selection, {}):
            self._clear_pending_selection(selection)
            return
        if self._pending_selection == selection:
            return
        meta = self._get_current_item_meta()
        if selection != self._selected_rating_item():
            return
        if not meta:
            self._update_window_properties({}, selection)
            return

        media_id = meta.get("id")
        if media_id:
            self._handle_trailer_update(media_id)
            if self._frame_displayed and self._frame_displayed[0] == selection:
                return
            result = self._get_cached_ratings(media_id, meta["media_type"])
            if result:
                self._update_window_properties(result, selection, media_id)
                self.last_set_id = result.get("imdbid") or media_id
                return

        if monotonic() - self._frame_selected_at >= 0.35:
            self._start_new_ratings_thread(meta, selection)

    def _get_cached_ratings(self, media_id, media_type, generation=None):
        if generation is None:
            generation = self._cache_generation
        key = (media_type, media_id)
        with self._frame_display_lock:
            if not self._is_current_generation(generation):
                return None
            if key in self._ratings_cache:
                until, result = self._ratings_cache.pop(key)
                if until > monotonic():
                    self._ratings_cache[key] = (until, result)
                    return result
        result = self.database.get_cached_ratings(media_id, media_type)
        if result:
            self._remember_ratings(media_type, (media_id,), result, generation)
        return result

    def _remember_ratings(self, media_type, ids, result, generation):
        with self._frame_display_lock:
            if not self._is_current_generation(generation):
                return
            until = monotonic() + 900
            for media_id in filter(None, ids):
                key = (media_type, str(media_id))
                self._ratings_cache[key] = (until, result)
                self._ratings_cache.move_to_end(key)
            while len(self._ratings_cache) > 128:
                self._ratings_cache.popitem(last=False)

    def _set_pending_selection(self, selection, req_seq: int) -> None:
        with self._frame_display_lock:
            if not selection or not selection[0]:
                return
            path, label, year = selection
            self._pending_selection = selection
            self._pending_seq = req_seq
            self.set_property("nimbus.frameRatingPendingLabel", label)
            self.set_property("nimbus.frameRatingPendingYear", year)
            self.set_property("nimbus.frameRatingPendingPath", path)

    def _clear_pending_selection(self, selection=None, req_seq=None) -> None:
        with self._frame_display_lock:
            if req_seq is not None and self._pending_seq != req_seq:
                return
            if selection is not None and self._pending_selection != selection:
                return
            self._pending_selection = None
            self._pending_seq = None
            self.clear_property("nimbus.frameRatingPendingPath")
            self.clear_property("nimbus.frameRatingPendingLabel")
            self.clear_property("nimbus.frameRatingPendingYear")

    def _start_new_ratings_thread(self, meta, selection):
        media_id = meta.get("id")
        media_type = meta["media_type"]
        key = (media_type, media_id) if media_id else (
            media_type, meta["title"].casefold(), meta["premiered"],
        )
        with self._rating_lock:
            # One slow ID lookup must not block the currently focused item.
            if key in self._ratings_in_flight or len(self._ratings_in_flight) >= 2:
                return
            self._ratings_in_flight.add(key)
            self._request_seq += 1
            request = self._request_seq
            self._set_pending_selection(selection, request)
        worker = Thread(target=self._fetch_ratings_thread,
                        args=(meta, selection, request, key, self._cache_generation), daemon=True)
        try:
            worker.start()
        except RuntimeError as error:
            self._finish_request(key, selection, request)
            xbmc.log(f"Could not start ratings lookup: {error}", xbmc.LOGWARNING)

    def _finish_request(self, key, selection, request):
        self._clear_pending_selection(selection, request)
        with self._rating_lock:
            self._ratings_in_flight.discard(key)

    def _fetch_mdblist(self, media_id, media_type):
        with self._rating_lock:
            if self._closed:
                return {}
            api_key = self.get_infolabel("Skin.String(mdblist_api_key)")
            if api_key != self._mdblist_key:
                self._close_idle_mdblist_clients()
                self._mdblist_key = api_key
            if not api_key:
                return {}
            client = (self._idle_mdblist_clients.pop() if self._idle_mdblist_clients
                      else MDbListClient(api_key))
        try:
            return client.get_ratings_from_api(media_id, media_type)
        finally:
            with self._rating_lock:
                if self._closed or api_key != self._mdblist_key:
                    client.session.close()
                else:
                    self._idle_mdblist_clients.append(client)

    def _close_idle_mdblist_clients(self):
        while self._idle_mdblist_clients:
            self._idle_mdblist_clients.pop().session.close()

    def close(self):
        with self._rating_lock:
            self._closed = True
            self._close_idle_mdblist_clients()

    def _fetch_ratings_thread(self, meta, selection, request, key, generation):
        try:
            if not self._is_current_generation(generation) or selection != self._selected_rating_item():
                return
            api_key = self.get_infolabel("Skin.String(mdblist_api_key)")
            media_id = meta.get("id")
            result = {}
            if api_key:
                imdb_id, tmdb_id = meta.get("imdb_id"), meta.get("tmdb_id")
                if not media_id:
                    imdb_id, tmdb_id = self._lookup_imdb_id(meta)
                    media_id = imdb_id or tmdb_id
                    if media_id:
                        result = self._get_cached_ratings(media_id, meta["media_type"], generation)
                if not result and media_id:
                    if selection != self._selected_rating_item():
                        return
                    result = self._fetch_mdblist(media_id, meta["media_type"])
                    if result:
                        if imdb_id:
                            result["imdbid"] = imdb_id
                        if tmdb_id:
                            result["tmdbid"] = tmdb_id
                        if not self.database.update_ratings(media_id, meta["media_type"], result, generation):
                            return
                        self._remember_ratings(
                            meta["media_type"], (media_id, result.get("imdbid"), result.get("tmdbid")),
                            result, generation,
                        )
            if request == self._request_seq and selection == self._selected_rating_item():
                self._update_window_properties(result or {}, selection, media_id, generation)
                if result:
                    self.last_set_id = result.get("imdbid") or media_id
        except Exception as error:
            if request == self._request_seq and selection == self._selected_rating_item():
                self._update_window_properties({}, selection, generation=generation)
            xbmc.log(f"Error fetching ratings: {error}", xbmc.LOGERROR)
        finally:
            self._finish_request(key, selection, request)

    def _is_current_generation(self, generation):
        return (generation == self._cache_generation
                and self._cache_signal == self.get_property("FrameRatingsCacheGeneration"))

    def _selected_rating_item(self):
        return tuple(self.get_infolabel(label) for label in (
            "ListItem.FilenameAndPath", "ListItem.Label", "ListItem.Year",
        ))

    def _restore_recent_ratings(self, selection):
        with self._frame_display_lock:
            entry = self._frame_recent.get(selection)
            if entry is None or entry[0] <= monotonic():
                return False
            self._frame_recent.move_to_end(selection)
            _, result, media_id = entry
        if self._frame_displayed is None or self._frame_displayed[0] != selection:
            self._update_window_properties(result, selection, media_id)
        if media_id:
            self.last_set_id = media_id
            self._handle_trailer_update(media_id)
        return True

    def _update_window_properties(self, result, selection, media_id=None, generation=None):
        with self._frame_display_lock:
            if not self._is_current_generation(self._cache_generation if generation is None else generation):
                return
            if selection != self._selected_rating_item() or not selection[0]:
                return
            if self._frame_displayed == (selection, result):
                return
            self.clear_property("nimbus.frameRatingPath")
            for key, value in {**EMPTY_RATINGS, **result}.items():
                if isinstance(value, (str, int, float)):
                    self.set_property(f"nimbus.{key}", str(value))
            path, label, year = selection
            self.set_property("nimbus.frameRatingLabel", label)
            self.set_property("nimbus.frameRatingYear", year)
            self.set_property("nimbus.frameRatingCacheGeneration", self._cache_signal)
            self.set_property("nimbus.frameRatingPath", path)
            self._frame_displayed = (selection, result)
            if result:
                key = result.get("imdbid") or media_id or result.get("tmdbid")
                self._frame_recent[selection] = (monotonic() + 900, result, key)
                self._frame_recent.move_to_end(selection)
                if len(self._frame_recent) > 128:
                    self._frame_recent.popitem(last=False)

    def _get_current_item_meta(self) -> Optional[Dict[str, Any]]:
        """Get metadata for the current item."""
        dbtype = self.get_infolabel("ListItem.DBTYPE").lower()
        path = self.get_infolabel("ListItem.Path")
        if not (
            dbtype in ["movie", "tvshow", "episode", "season"]
            or path.startswith("plugin://plugin.video.mediafusion")
        ):
            return None

        # Try direct ID lookup first
        imdb_id = (
            self.get_infolabel("ListItem.IMDBNumber")
            or self.get_infolabel("ListItem.Property(imdb)")
        )
        if not imdb_id and xbmc.getCondVisibility("Window.IsActive(videoosd) | Window.IsActive(seekbar)"):
            imdb_id = self.get_infolabel("VideoPlayer.IMDBNumber")
        tmdb_id = self.get_infolabel(
            "ListItem.Property(TMDb_ID)"
        ) or self.get_infolabel("ListItem.Property(tmdb)")

        media_type = "movie" if dbtype == "movie" else "tv"
        if imdb_id and imdb_id.startswith("tt"):
            return {"id": imdb_id, "imdb_id": imdb_id, "tmdb_id": tmdb_id, "media_type": media_type}
        if tmdb_id:
            return {"id": tmdb_id, "tmdb_id": tmdb_id, "media_type": media_type}
        title = self.get_infolabel("ListItem.Label")
        if not title:
            return None
        return {
            "title": title,
            "premiered": self.get_infolabel("ListItem.Premiered") or self.get_infolabel("ListItem.Year"),
            "media_type": media_type,
        }

    def _lookup_imdb_id(
        self, meta: Dict[str, Any]
    ) -> Tuple[Optional[str], Optional[str]]:
        """Lookup IMDb ID and TMDb ID for given metadata."""
        title = meta.get("title")
        if not title:
            return None, None

        premiered = meta.get("premiered")
        media_type = meta.get("media_type", "movie")

        if media_type == "tv":
            title = self._clean_tv_title(title)

        year = self._extract_year(premiered)

        # Check cache first
        cached_imdb_id, cached_tmdb_id = self.database.get_cached_ids(
            title, year, media_type
        )
        if cached_imdb_id or cached_tmdb_id:
            return cached_imdb_id, cached_tmdb_id

        # Try TMDb lookup
        client = TMDbClient(TMDB_API_KEY)
        with client.session:
            found_imdb_id, found_tmdb_id = client.search_by_info(title, premiered, media_type)

        if found_imdb_id or found_tmdb_id:
            self.database.cache_ids(
                title, year, media_type, found_imdb_id, found_tmdb_id
            )

        return found_imdb_id, found_tmdb_id

    def _clean_tv_title(self, title: str) -> str:
        """Clean TV show title by removing season information."""
        return re.sub(r"\s+season\s+\d+.*$", "", title, flags=re.IGNORECASE).strip()

    def _extract_year(self, premiered: Optional[str]) -> Optional[str]:
        """Extract year from premiered date."""
        if not premiered:
            return None

        if "/" in premiered:
            parts = premiered.split("/")
            return parts[2] if len(parts) == 3 and parts[2].isdigit() else None

        return premiered[:4] if premiered else None

    def _handle_trailer_update(self, media_id: str) -> None:
        """Handle trailer updates for the current item."""
        if media_id == self.last_set_id and media_id != self.last_trailer_id:
            self.current_trailer_ready_status = self.get_property(
                "nimbus.trailer_ready"
            )
            if self.current_trailer_ready_status != "true":
                self.set_property("nimbus.trailer_ready", "true")
                trailer_url = self.get_infolabel(
                    "Window(Home).Property(nimbus.trailer)"
                )
                if trailer_url:
                    match = re.search(VIDEO_ID_PATTERN, trailer_url)
                    if match:
                        video_id = match.group(1)
                        play_url = (
                            f"plugin://plugin.video.youtube/play/?video_id={video_id}"
                        )
                        xbmc.executebuiltin(
                            f"Skin.SetString(TrailerPlaybackURL,{play_url})"
                        )
                        self.last_trailer_id = media_id
        else:
            self.clear_property("nimbus.trailer_ready")
