import argparse
import json
import logging
import time
from dataclasses import asdict

from src.common.config import PROJECT_ROOT, load_config
from src.common.logging_setup import configure_logging
from src.window.window_manager import WindowManager

logger = logging.getLogger(__name__)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Phase 1 client-window diagnostics; no input")
    parser.add_argument("--config", default=str(PROJECT_ROOT / "config.json"))
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args(argv)
    configure_logging()
    try:
        config = load_config(args.config)
        manager = WindowManager(config.window_title)
        while True:
            window = manager.find_target_window()
            if window:
                data = asdict(window)
                data["capture_safe"] = manager.is_capture_safe(window.hwnd)
                data["standard_client_size"] = (
                    window.client_width, window.client_height) == (1366, 768)
                logger.info("event=WINDOW_DEBUG %s", json.dumps(data, ensure_ascii=False))
            else:
                logger.warning("event=WINDOW_DEBUG error=%s", manager.last_error)
            if args.once:
                return 0 if window else 2
            time.sleep(1)
    except KeyboardInterrupt:
        return 0
    except Exception:
        logger.exception("event=WINDOW_DEBUG_FAILED")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
