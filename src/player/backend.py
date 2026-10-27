"""One persisted selection controls both viewport identity and minimap detection."""

BACKENDS = {'legacy': '旧版人物识别＋小地图', 'standalone': '新版人物识别＋小地图'}


def localization_backend(cfg):
    value = cfg.get('localization', {}).get('backend', 'legacy')
    if not isinstance(value, str) or value not in BACKENDS:
        raise ValueError('localization.backend 必须为 legacy 或 standalone')
    return value
