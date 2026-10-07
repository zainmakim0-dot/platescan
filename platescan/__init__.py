"""platescan: read license plates from photos or a live camera in milliseconds."""
import os

__version__ = "0.2.0"

# The largest picture platescan decodes. A small file can still be a huge picture (an
# 8000x8000 PNG of one colour is half a megabyte and decodes to gigabytes). OpenCV reads its
# own cap from the environment when it is first imported, and refuses anything bigger in
# imdecode/imread; this package is imported before cv2 (every entry point is in it), so the
# cap is set here. Uploads also check the header first and the decoded size after.
MAX_PIXELS = 50_000_000
os.environ["OPENCV_IO_MAX_IMAGE_PIXELS"] = str(MAX_PIXELS)
