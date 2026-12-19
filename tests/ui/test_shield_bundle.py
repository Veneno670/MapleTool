import hashlib
import io
import random
import struct

import pytest
from Crypto.Cipher import AES
from Crypto.Util.Padding import pad

from src.bundle_parser.shield_bundle import SHIELD_MAGIC, ShieldBundleStream, open_bundle_stream
from src.bundle_parser import maple_bundle, stream_bundle
from tests.ui.test_stream_bundle import bundle_file


def envelope(data, prefix_size=4096):
    prefix_size = min(prefix_size, len(data))
    key, iv = bytes(range(32)), bytes(range(16))
    encrypted = AES.new(key, AES.MODE_CBC, iv).encrypt(pad(data[:prefix_size], 16))
    payload = SHIELD_MAGIC + struct.pack('<II', prefix_size, len(encrypted)) + encrypted + key + iv
    return payload + hashlib.sha256(payload).digest() + data[prefix_size:]


@pytest.mark.parametrize('prefix_size', [16, 4096, 8000])
def test_virtual_stream_matches_plaintext_and_preserves_source(tmp_path, prefix_size):
    data = b'UnityFS\0' + bytes(range(256)) * 24
    path = tmp_path / 'wrapped.bundle'
    encoded = envelope(data, prefix_size)
    path.write_bytes(encoded)
    source_hash = hashlib.sha256(encoded).digest()
    with open_bundle_stream(path) as stream:
        boundary = min(prefix_size, len(data))
        stream.seek(boundary - 3)
        assert stream.read(20) == data[boundary - 3:boundary + 17]
        rng = random.Random(17)
        for _ in range(100):
            position, size = rng.randrange(len(data) + 20), rng.randrange(200)
            assert stream.seek(position) == position
            assert stream.read(size) == data[position:position + size]
        stream.seek(-13, 2)
        assert stream.read() == data[-13:]
        assert stream.read() == b''
        stream.seek(0)
        assert stream.read() == data
        with pytest.raises(ValueError):
            stream.seek(-1)
    assert stream.closed and stream.source.closed
    assert hashlib.sha256(path.read_bytes()).digest() == source_hash


@pytest.mark.parametrize('failure', ['short_header', 'bad_length', 'truncated', 'checksum', 'padding', 'not_unity'])
def test_bad_envelopes_are_rejected_and_closed(failure):
    encoded = bytearray(envelope(b'UnityFS\0' + b'x' * 120))
    if failure == 'short_header':
        encoded = encoded[:8]
    elif failure == 'bad_length':
        struct.pack_into('<I', encoded, 4, 0xffffffff)
    elif failure == 'truncated':
        encoded = encoded[:-1]
    elif failure == 'checksum':
        encoded[12] ^= 1
    elif failure == 'padding':
        # Alter the preceding CBC block's last byte so final padding is invalid.
        cipher_size = struct.unpack_from('<I', encoded, 8)[0]
        encoded[12 + cipher_size - 17] ^= 1
        encoded[-32:] = hashlib.sha256(encoded[:-32]).digest()
    else:
        encoded = envelope(b'NotUnity' + b'x' * 120)
    source = io.BytesIO(encoded)
    with pytest.raises(ValueError):
        ShieldBundleStream(source)
    assert source.closed


@pytest.mark.parametrize('at_end', [False, True])
def test_wrapped_bundle_loads_lazily(tmp_path, monkeypatch, at_end):
    monkeypatch.setattr(stream_bundle.time, 'sleep', lambda _: None)
    path, data = bundle_file(tmp_path, at_end)
    path.write_bytes(envelope(path.read_bytes(), 128))
    env = stream_bundle.load_bundle(path)
    try:
        reader = env.files['payload.resS']
        reader.Position = 65530
        assert reader.read_bytes(16) == data[65530:65546]
        assert env.stream_owner.cache_bytes <= stream_bundle.CACHE_BYTES
    finally:
        env.stream_owner.close()
    assert env.stream_owner.file.source.closed


@pytest.mark.parametrize('wrapped', [False, True])
@pytest.mark.parametrize('command', ['inspect', 'extract'])
def test_cli_uses_stream_loader_and_closes_owner(tmp_path, monkeypatch, wrapped, command):
    import json

    monkeypatch.setattr(stream_bundle.time, 'sleep', lambda _: None)
    source = tmp_path / 'source'
    source.mkdir()
    path, _ = bundle_file(source)
    if wrapped:
        path.write_bytes(envelope(path.read_bytes(), 128))
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    loaded = []
    original = stream_bundle.load_bundle

    def load(path):
        env = original(path)
        loaded.append(env)
        return env

    monkeypatch.setattr(stream_bundle, 'load_bundle', load)
    output = tmp_path / 'output'
    assert maple_bundle.main([command, '--source', str(path), '--output', str(output)]) == 0
    assert len(loaded) == 1 and loaded[0].stream_owner.file.closed
    report = json.loads(next(output.glob('*/summary.json')).read_text(encoding='utf-8'))
    assert report['bundles'][0]['sha256'] == digest
    assert report['bundles'][0]['signature'] == ('AddressableShield' if wrapped else 'UnityFS')
