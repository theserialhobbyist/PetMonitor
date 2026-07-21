"""Pi Camera capture via the libcamera ``rpicam-jpeg`` CLI.

Shelling out to ``rpicam-jpeg`` avoids any Python camera dependency (no
``picamera2``/``libcamera`` Python bindings to install), which keeps the
project replicable on a stock Pi OS Bookworm image where ``rpicam-jpeg``
is already present.

Camera support is OPTIONAL and disabled by default (see config.CAMERA_ENABLED).
This class is only instantiated by main.py when the camera is enabled.
"""

import os
import subprocess
import logging

import config

logger = logging.getLogger(__name__)


class Camera:
    """Capture JPEG stills using the rpicam-jpeg command-line tool."""

    def __init__(self):
        self._width = config.CAMERA_WIDTH
        self._height = config.CAMERA_HEIGHT
        self._quality = config.CAMERA_QUALITY

    def capture_jpeg(self, dest_path):
        """Capture a single JPEG to ``dest_path``.

        Args:
            dest_path: Filesystem path for the output JPEG.
        Returns:
            bool: True if the capture succeeded and a non-empty file exists.
        """
        os.makedirs(os.path.dirname(dest_path), exist_ok=True)

        # -n: no preview window (headless). -t: capture timeout in ms; a short
        # delay lets auto-exposure/AWB settle before the frame is taken.
        cmd = [
            "rpicam-jpeg",
            "-o", dest_path,
            "--width", str(self._width),
            "--height", str(self._height),
            "-q", str(self._quality),
            "-n",
            "-t", "1500",
        ]

        try:
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=15,
            )
        except FileNotFoundError:
            logger.error(
                "rpicam-jpeg not found. Install libcamera apps or disable the "
                "camera ([camera] enabled=false)."
            )
            return False
        except subprocess.TimeoutExpired:
            logger.error("rpicam-jpeg timed out capturing %s", dest_path)
            return False
        except Exception:
            logger.exception("rpicam-jpeg failed")
            return False

        if result.returncode != 0:
            logger.error(
                "rpicam-jpeg exited %d: %s",
                result.returncode,
                (result.stderr or "").strip(),
            )
            return False

        if not os.path.isfile(dest_path) or os.path.getsize(dest_path) == 0:
            logger.error("rpicam-jpeg produced no output at %s", dest_path)
            return False

        logger.debug(
            "Captured %s (%dx%d, %d bytes)",
            dest_path, self._width, self._height, os.path.getsize(dest_path),
        )
        return True
