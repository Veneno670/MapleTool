import argparse
import logging

from src.common.config import PROJECT_ROOT
from src.common.enums import RuntimeState
from src.common.logging_setup import configure_logging
from src.runtime.phase1_runtime import Phase1Runtime

logger = logging.getLogger(__name__)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Short, explicitly confirmed game input tests")
    parser.add_argument("--config", default=str(PROJECT_ROOT / "config.json"))
    args = parser.parse_args(argv)
    configure_logging()
    runtime = Phase1Runtime(args.config)
    try:
        runtime.start()
        status = runtime.get_status()
        logger.info("event=INPUT_TEST_TARGET title=%s hwnd=%s mode=%s gate=%s state=%s",
                    status.window.title if status.window else None,
                    status.input_state.target_hwnd, status.input_state.mode,
                    status.input_state.gate_state.value, status.runtime_state.value)
        if status.runtime_state is not RuntimeState.READY:
            logger.error("event=INPUT_TEST_BLOCKED reason=%s", status.last_error)
            return 2
        for key, duration in (("left", 200), ("right", 200), ("jump", 100)):
            logger.warning("event=INPUT_TEST_CONFIRM key=%s duration_ms=%s "
                           "输入 START 才执行；F6 急停；其他输入结束", key, duration)
            if input().strip() != "START":
                return 0
            # Console focus may have blocked the running foreground gate while
            # waiting. This explicit confirmation authorizes a fresh revalidation.
            runtime.resume()
            if runtime.get_status().runtime_state is not RuntimeState.READY:
                logger.error("event=INPUT_TEST_BLOCKED reason=%s", runtime.get_status().last_error)
                return 2
            try:
                ok = runtime.input_driver.press(key, duration)
                logger.info("event=INPUT_TEST_RESULT key=%s success=%s", key, ok)
                if not ok:
                    return 2
            finally:
                runtime.input_driver.release_all()
        return 0
    except (KeyboardInterrupt, EOFError):
        return 0
    except Exception:
        logger.exception("event=INPUT_TEST_FAILED")
        return 1
    finally:
        runtime.stop()


if __name__ == "__main__":
    raise SystemExit(main())
