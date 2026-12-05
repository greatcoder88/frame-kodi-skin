import xbmc
import xbmcgui
import threading
from typing import Optional, Type
from dataclasses import dataclass
from ..image import BLUR_CONTAINER, ImageBlur


SETTLED_ARTWORK = {
    10000: ("Control.GetLabel(8986)", "FrameHeroArt"),
    11121: ("Control.GetLabel(8895)", "FrameSearchArt"),
}


@dataclass
class ImageAnalysisConfig:
    enabled: bool = False
    radius: str = "30"  # Changed default to match original
    saturation: str = "1.5"

    @classmethod
    def from_skin_settings(cls):
        """Create config from current skin settings"""
        if not xbmc.getCondVisibility("Skin.HasSetting(Enable.BackgroundBlur)"):
            return cls()
        return cls(
            enabled=True,
            radius=xbmc.getInfoLabel("Skin.String(BlurRadius)") or "30",
            saturation=xbmc.getInfoLabel("Skin.String(BlurSaturation)") or "1.5",
        )


class ImageMonitor(threading.Thread):
    """Monitors and analyzes images in a separate thread."""

    def __init__(
        self,
        analyzer_class: Type[ImageBlur],
        config: Optional[ImageAnalysisConfig] = None,
    ):
        super().__init__()
        self.analyzer_class = analyzer_class
        self.config = config or ImageAnalysisConfig()
        self._stop_event = threading.Event()
        self.daemon = True

    def run(self) -> None:
        """Main monitoring loop."""
        monitor = xbmc.Monitor()
        home = xbmcgui.Window(10000)
        previous_image = ""
        previous_hero = None
        analyzed = None
        while not self._stop_event.is_set() and not monitor.abortRequested():
            try:
                if self._is_paused():
                    previous_image = ""
                    analyzed = None
                    previous_hero = None
                    monitor.waitForAbort(2)
                    continue

                if self._not_nimbus():
                    previous_image = ""
                    analyzed = None
                    previous_hero = None
                    monitor.waitForAbort(15)
                    continue

                window = xbmcgui.getCurrentWindowId()
                artwork = SETTLED_ARTWORK.get(window)
                if artwork:
                    label, prop = artwork
                    image = xbmc.getInfoLabel(label)
                    section = xbmc.getInfoLabel("Container(9000).ListItem.Property(id)") if window == 10000 else ""
                    candidate = (prop, image, section)
                    if candidate != previous_hero:
                        previous_hero = candidate
                    else:
                        if image != home.getProperty(prop):
                            home.setProperty(prop, image)
                        if window == 10000 and section != home.getProperty("FrameHeroSection"):
                            home.setProperty("FrameHeroSection", section)
                else:
                    previous_hero = None

                current_config = ImageAnalysisConfig.from_skin_settings()

                if current_config.enabled:
                    image = xbmc.getInfoLabel(f"Control.GetLabel({BLUR_CONTAINER})")
                    target = (image, current_config)
                    if image and image == previous_image and target != analyzed:
                        self.analyzer_class(
                            file=image,
                            radius=current_config.radius,
                            saturation=current_config.saturation,
                        )
                        analyzed = target
                    previous_image = image
                    monitor.waitForAbort(0.2)
                else:
                    previous_image = ""
                    analyzed = None
                    monitor.waitForAbort(0.2 if artwork else 0.5)

            except Exception as e:
                xbmc.log(f"Image analysis error: {str(e)}", xbmc.LOGERROR)
                monitor.waitForAbort(0.2)

    def _is_paused(self) -> bool:
        return (
            xbmc.getInfoLabel("Window(Home).Property(pause_services)") == "true"
            or xbmc.getCondVisibility(
                "Window.IsVisible(fullscreenvideo) + !Window.IsVisible(videoosd) + !Window.IsVisible(seekbar)"
            )
        )

    def _not_nimbus(self) -> bool:
        return xbmc.getSkinDir() != "skin.frame"

    def stop(self) -> None:
        self._stop_event.set()
