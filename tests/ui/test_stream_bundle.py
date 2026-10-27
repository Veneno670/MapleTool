import struct
import hashlib

import pytest
from UnityPy.helpers.CompressionHelper import compress_lz4

from tools.bundle_parser import stream_bundle as streaming


def bundle_file(tmp_path, at_end=False):
    blocks = [bytes(range(256)) * 256, b"tail" * 16384]
    packed = [compress_lz4(b) for b in blocks]
    info = bytes(16) + struct.pack(">i", len(blocks))
    for raw, block in zip(blocks, packed):
        info += struct.pack(">IIH", len(raw), len(block), 2)
    info += struct.pack(">iqqI", 1, 0, sum(map(len, blocks)), 0) + b"payload.resS\0"
    compressed_info = compress_lz4(info)
    prefix = b"UnityFS\0" + struct.pack(">I", 7) + b"2022.3.1f1\0" * 2
    header_length = (len(prefix) + 20 + 15) & ~15
    size = header_length + len(compressed_info) + sum(map(len, packed))
    header = prefix + struct.pack(">qIII", size, len(compressed_info), len(info), 0x42 | (0x80 if at_end else 0))
    header += bytes(header_length - len(header))
    path = tmp_path / "test.bundle"
    path.write_bytes(header + (b"".join(packed) + compressed_info if at_end else compressed_info + b"".join(packed)))
    return path, b"".join(blocks)


@pytest.mark.parametrize("at_end", [False, True])
def test_lazy_cross_block_read_and_seek(tmp_path, at_end, monkeypatch):
    monkeypatch.setattr(streaming.time, "sleep", lambda _: None)
    path, original = bundle_file(tmp_path, at_end)
    owner = streaming.BundleStream(path)
    try:
        assert owner.blocks_decoded == 0
        stream = streaming.MemberStream(owner, 0, len(original))
        stream.seek(65530)
        assert stream.read(16) == original[65530:65546]
        assert owner.blocks_decoded == 2
        stream.seek(-10, 2)
        assert stream.read() == original[-10:]
        assert stream.read() == b""
        assert owner.cache_bytes <= streaming.CACHE_BYTES
        with pytest.raises(ValueError):
            owner.read_at(0, streaming.MAX_READ + 1)
    finally:
        owner.close()
    assert owner.file.closed


def test_unity_environment_keeps_lazy_resource_stream(tmp_path, monkeypatch):
    monkeypatch.setattr(streaming.time, "sleep", lambda _: None)
    path, original = bundle_file(tmp_path)
    env = streaming.load_bundle(path)
    try:
        reader = env.files["payload.resS"]
        reader.Position = 65530
        assert reader.read_bytes(16) == original[65530:65546]
    finally:
        env.stream_owner.close()


def test_source_hash_is_exact_and_paced(tmp_path, monkeypatch):
    path = tmp_path / "source"
    data = b"source" * 200000
    path.write_bytes(data)
    sleeps = []
    monkeypatch.setattr(streaming.time, "sleep", sleeps.append)
    assert streaming.source_digest(path) == hashlib.sha256(data).hexdigest()
    assert len(sleeps) == 2 and sum(sleeps) > 0
