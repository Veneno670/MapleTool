"""Single process live host. Production imports are confined to main()."""
import json
import logging
from pathlib import Path
import sys
from urllib.parse import urlparse
from src.ui.bridge_client import BridgeInfo, call, BridgeError


def existing_console(info_path):
    path=Path(info_path)
    if not path.exists(): return False
    try:
        data=json.loads(path.read_text(encoding='utf-8'))
        url=data['url']; parsed=urlparse(url)
        if parsed.scheme!='http' or parsed.hostname not in ('127.0.0.1','localhost','::1'):
            raise ValueError('桥接地址必须是本机 HTTP 地址')
        status,_=call(BridgeInfo(url,data['token']),'GET','/status',timeout=1.)
        return status==200
    except (OSError,ValueError,KeyError,TypeError,BridgeError):
        return False


class CoreProxy:
    """Reserve the exclusive bridge port before constructing devices."""
    core=None
    def __getattr__(self,name):
        if self.core is None: raise RuntimeError('核心正在启动')
        return getattr(self.core,name)


def serve(cfg, runtime, app, root, *, core_factory, bridge_factory, window_factory,
          backend_factory, paths_factory, started=None):
    proxy=CoreProxy(); core=backend=window=bridge=None
    bridge_started=False
    try:
        b = cfg.get('bridge') or {}
        if b.get('enabled', False):
            bridge = bridge_factory(proxy, b['host'], int(b['port']), runtime/'bridge.json')
        core=core_factory(cfg); proxy.core=core
        backend=backend_factory(core,commands_enabled=True,capture_logs=True)
        core.start()
        if bridge is not None:
            bridge.start(); bridge_started=True
        window=window_factory(paths_factory(runtime/'m7'),root=root,data_root=root/'data/maps',
                              backend=backend,startup=cfg,log_directory=runtime/'logs')
        window.show()
        if started is not None: started()
        return app.exec()
    finally:
        # Each cleanup runs even when the preceding device cleanup fails.
        actions=[]
        if window is not None: actions.append(window.close_live)
        if backend is not None: actions.append(backend.close)
        if bridge is not None:
            actions.append(bridge.stop if bridge_started else bridge.httpd.server_close)
        if core is not None: actions.append(core.shutdown)
        for action in actions:
            try: action()
            except Exception: logging.exception('主界面退出回收失败')


def main(argv=None):
    import argparse
    parser=argparse.ArgumentParser(description='MAPLETOOL 真实后端主界面')
    parser.parse_args(argv)
    from src.ui.launcher import admin, elevate
    if not admin():
        return 0 if elevate(list(argv or []),module='src.ui.host') else 1
    from src.common.os_env import enable_dpi_awareness
    enable_dpi_awareness()
    from PySide6.QtWidgets import QApplication, QMessageBox
    from PySide6.QtCore import QLockFile
    from src.common.config import ROOT, load_config, runtime_dir
    from src.common.logging_setup import setup_logging, shutdown_logging
    from src.core import ConsoleCore
    from src.bridge.server import BridgeServer
    from src.ui.core_adapter import CoreBackend
    from src.ui.workspace.window import WorkspaceWindow
    from src.ui.paths import PreviewPaths
    from src.ui.icons import load_fonts, use_app_icon
    from src.common.gc_tuning import freeze_long_lived
    app=QApplication.instance() or QApplication(sys.argv[:1]); load_fonts(); use_app_icon(app)
    lock=None
    logging_started=False
    try:
        from src.ui.character_profiles import CharacterProfiles
        runtime=runtime_dir(load_config())
        lock=QLockFile(str(runtime/'mapletool-host.lock'))
        lock.setStaleLockTime(0)  # Long-running hosts must never expire by age.
        if not lock.tryLock(0) or existing_console(runtime/'bridge.json'):
            raise RuntimeError('MapleTool 主界面已在运行，请先关闭已有实例')
        CharacterProfiles(ROOT).migrate_legacy()
        cfg=load_config()
        if runtime_dir(cfg).resolve() != runtime.resolve():
            raise RuntimeError('启动期间运行目录已更改，请重新启动')
        logging_started=True
        setup_logging(runtime, config=cfg)
        from src.mapimport.worker import recover_pending_imports
        recover_pending_imports(ROOT/'data'/'maps')
        return serve(cfg,runtime,app,ROOT,core_factory=ConsoleCore,bridge_factory=BridgeServer,
                     window_factory=WorkspaceWindow,backend_factory=CoreBackend,paths_factory=PreviewPaths,
                     # 库和模板都已加载：把常驻对象移出垃圾回收范围，避免巡逻中整代回收的约 130ms 全线程停顿
                     started=lambda:freeze_long_lived('启动完成'))
    except Exception as exc:
        logging.exception('MAPLETOOL 启动失败')
        QMessageBox.critical(None,'MAPLETOOL 启动失败',str(exc))
        return 1
    finally:
        try:
            if logging_started:
                shutdown_logging()
        finally:
            if lock is not None and lock.isLocked():
                lock.unlock()


if __name__=='__main__': raise SystemExit(main(sys.argv[1:]))
