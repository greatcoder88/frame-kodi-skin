import json
import xbmc, xbmcgui, xbmcvfs
from threading import Timer
from playback_tracks import refresh_subtitles

from modules.monitors.image import ImageMonitor, ImageBlur, ImageAnalysisConfig
from modules.config import SETTINGS_PATH


class Service(xbmc.Monitor):
    """Main service class that coordinates monitor and rating lookups."""

    def __init__(self):
        super().__init__()
        self.subtitle_refresh = None
        self._initialize()

    def _initialize(self):
        """Initialize service components."""
        if not xbmcvfs.exists(SETTINGS_PATH):
            xbmcvfs.mkdir(SETTINGS_PATH)

        self.home_window = xbmcgui.Window(10000)
        self.get_infolabel = xbmc.getInfoLabel
        self.get_visibility = xbmc.getCondVisibility
        self.image_monitor = ImageMonitor(ImageBlur, ImageAnalysisConfig())
        self.ratings_monitor = None

    def run(self):
        """Start the service and monitor."""
        self.image_monitor.start()
        try:
            while not self.abortRequested():
                if self._should_pause():
                    self.waitForAbort(2)
                    continue

                if self.ratings_monitor is None:
                    try:
                        from modules.databases.ratings import RatingsDatabase
                        from modules.monitors.ratings import RatingsMonitor

                        self.ratings_monitor = RatingsMonitor(RatingsDatabase(), self.home_window)
                    except ImportError as error:
                        xbmc.log(f"Frame ratings dependency unavailable: {error}", xbmc.LOGWARNING)
                        self.waitForAbort(15)
                        continue
                self.ratings_monitor.process_current_item()
                self.waitForAbort(0.2)
        finally:
            if self.ratings_monitor is not None:
                self.ratings_monitor.close()
            self.image_monitor.stop()
            if self.subtitle_refresh is not None:
                self.subtitle_refresh.cancel()

    def _should_pause(self):
        """Determine if service should pause."""
        if self.home_window.getProperty("pause_services") == "true":
            return True

        if xbmc.getSkinDir() != "skin.frame":
            return True

        if self.get_visibility("Window.IsVisible(fullscreenvideo) + !Window.IsVisible(videoosd) + !Window.IsVisible(seekbar)"):
            return True

        if not self.get_infolabel("Skin.String(mdblist_api_key)"):
            return True

        if not self.get_visibility(
            "Window.IsVisible(videos) | Window.IsVisible(home) | Window.IsVisible(11121) | Window.IsActive(movieinformation) | [[Window.IsVisible(videoosd) | Window.IsVisible(seekbar)] + Skin.HasSetting(Enable.DetailedOSD) + !Skin.HasSetting(Disable.OSDRatings)]"
        ):
            return True

        return False

    def onNotification(self, sender, method, data):
        """Handle Kodi notifications."""
        if method == "Player.OnPropertyChanged" and xbmc.getSkinDir() == "skin.frame":
            try:
                properties = json.loads(data).get("property", {})
            except (TypeError, ValueError):
                return
            if "currentsubtitle" in properties or "subtitleenabled" in properties:
                # Kodi announces the stream change before the player updates
                # the selection read by the subtitle directory's JSON-RPC call.
                if self.subtitle_refresh is not None:
                    self.subtitle_refresh.cancel()
                self.subtitle_refresh = Timer(0.6, refresh_subtitles)
                self.subtitle_refresh.daemon = True
                self.subtitle_refresh.start()

        if sender == "xbmc":
            if method in ("GUI.OnScreensaverActivated", "System.OnSleep"):
                self.home_window.setProperty("pause_services", "true")
            elif method in ("GUI.OnScreensaverDeactivated", "System.OnWake"):
                self.home_window.clearProperty("pause_services")


if __name__ == "__main__":
    service = Service()
    service.run()
