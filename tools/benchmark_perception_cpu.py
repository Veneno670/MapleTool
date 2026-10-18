"""Read-only live frame replay: compare serial and parallel perception, without input commands.

Run with python -m tools.benchmark_perception_cpu --frames 12 --rounds 4.
Reports processing latency, not live preview FPS. Both modes replay identical frames.
"""
import argparse
import copy
import json
import time
from dataclasses import asdict
from pathlib import Path
from urllib.request import Request, urlopen

import cv2
import numpy as np

from src.common.config import ROOT, load_config
from src.capture.capture import FramePacket
from src.perception.engine import PerceptionEngine
from src.perception.observation import ObservationStore
from src.world.localizer import Pose


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--frames', type=int, default=12)
    parser.add_argument('--rounds', type=int, default=4)
    parser.add_argument('--image-dir', type=Path, help='Replay saved PNGs instead of reading the live bridge')
    parser.add_argument('--map-id', help='Required with --image-dir')
    args = parser.parse_args()
    if args.frames < 1 or args.rounds < 2:
        parser.error('frames >= 1 and rounds >= 2 required')
    cfg = load_config()
    if args.image_dir and not args.map_id:
        parser.error('--image-dir requires --map-id')
    bridge = None if args.image_dir else json.loads((ROOT / '.runtime/bridge.json').read_text(encoding='utf-8'))

    def request(path):
        return urlopen(Request(bridge['url'] + path, headers={'X-Token': bridge['token']}), timeout=10)

    def map_id():
        if args.image_dir:
            return args.map_id
        with request('/patrol/routes') as response:
            return json.load(response)['map_id']

    current_map = map_id()
    doc = json.loads((ROOT / 'data/maps' / current_map / 'map.json').read_text(encoding='utf-8'))
    mob_ids = sorted({str(life['id']).zfill(7) for life in doc.get('life', []) if life.get('type') == 'm'})
    observations = []
    files = sorted(args.image_dir.glob('*.png')) if args.image_dir else []
    metadata = {}
    if args.image_dir and (args.image_dir / 'index.jsonl').is_file():
        for line in (args.image_dir / 'index.jsonl').read_text(encoding='utf-8').splitlines():
            item = json.loads(line)
            metadata[item['file']] = item
    if args.image_dir and len(files) < args.frames:
        parser.error('Not enough PNG frames')
    for index in range(args.frames):
        if args.image_dir:
            image = cv2.imdecode(np.fromfile(files[index], np.uint8), cv2.IMREAD_COLOR)
            meta = metadata.get(files[index].name, {})
        else:
            with request('/frame?metadata=1') as response:
                meta = json.loads(response.headers['X-Observation'])
                image = cv2.imdecode(np.frombuffer(response.read(), np.uint8), cv2.IMREAD_COLOR)
        if image is None:
            raise RuntimeError('Invalid frame')
        ts = 1 + index / 12
        pose = meta.get('pose') or {}
        store = ObservationStore()
        store.publish(FramePacket(image, ts, index, 'replay'),
                      Pose(bool(pose.get('ok')), '', ts, x=pose.get('x'), feet_y=pose.get('feet_y')),
                      [], meta.get('facing', 'right'))
        observations.append(store.latest)
        if not args.image_dir:
            time.sleep(.1)
    if map_id() != current_map:
        raise RuntimeError('Map changed during capture; rerun on one map')
    cv2.setNumThreads(int(cfg['perception'].get('opencv_threads', 1)))
    samples = {False: [], True: []}
    reference = None
    for round_index in range(args.rounds):
        for parallel in ([False, True] if round_index % 2 == 0 else [True, False]):
            settings = copy.deepcopy(cfg)
            settings['perception']['parallel_detection'] = parallel
            engine = PerceptionEngine(ROOT / 'data/templates', mob_ids, settings)
            try:
                for _ in range(3):
                    engine.process(observations[0])
                engine.tracker.reset()
                outputs = []
                for observation in observations:
                    result = engine.process(observation)
                    samples[parallel].append(result.processing_ms)
                    outputs.append({'self': asdict(result.self_obs),
                                    'mobs': [asdict(mob) for mob in result.mobs],
                                    'attack': asdict(result.attack), 'error': result.error})
                if reference is None:
                    reference = outputs
                if outputs != reference:
                    raise AssertionError('Serial/parallel replay outputs differ')
            finally:
                engine.close()
    report = {'map_id': current_map, 'frames': args.frames, 'rounds': args.rounds,
              'outputs_equal': True, 'opencv_threads': cv2.getNumThreads(),
              'player_found_frames': sum(item['self']['position'] in ('visual', 'estimated')
                                          for item in reference),
              'mob_tracks_total': sum(len(item['mobs']) for item in reference)}
    for parallel, values in samples.items():
        report['parallel' if parallel else 'serial'] = {
            'p50_ms': round(float(np.median(values)), 3),
            'p95_ms': round(float(np.percentile(values, 95)), 3),
            'mean_ms': round(float(np.mean(values)), 3), 'samples': len(values)}
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
