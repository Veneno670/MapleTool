import struct

import pytest

from src.bundle_parser.wzjs import decode_wzjs, WzjsError


def scalar_payload(version, value):
    """Minimal serialized WZ tree containing a signed 64-bit integer."""
    data = bytearray(b'WZJS' + struct.pack('<i', version))
    data += struct.pack('<8i', 2, 0, -1, 1, 1, -1, 0, 0)
    data += struct.pack('<8i', 7, 1, 0, -1, 0, 0, 1, 0)
    h = [0] * 36
    h[0:2] = [2, 8]
    h[2:4] = [1, len(data)]
    data += struct.pack('<i', 1)
    h[12:14] = [1, len(data)]
    data += struct.pack('<q', value)
    for slot, strings in [(26, ['', 'range']), (29, ['', 'range']), (32, [])]:
        start = len(data)
        offsets = [0]
        for string in strings:
            data += string.encode()
            offsets.append(len(data) - start)
        h[slot:slot + 3] = [len(strings), start, len(data)]
        data += struct.pack('<' + 'i' * len(offsets), *offsets)
    h[35] = len(data)
    return struct.pack('<36i', *h) + data


@pytest.mark.parametrize('version', [5, 6])
@pytest.mark.parametrize('value', [100000, 2**53 + 1, -(2**63), 2**63 - 1])
def test_versions_preserve_signed_int64(version, value):
    assert decode_wzjs(scalar_payload(version, value)) == {'range': value}


def test_unknown_version_still_rejected():
    with pytest.raises(WzjsError, match='Unsupported WZJS version 7'):
        decode_wzjs(scalar_payload(7, 100000))


def test_int64_pool_must_stay_within_payload():
    raw = bytearray(scalar_payload(6, 100000))
    struct.pack_into('<i', raw, 13 * 4, len(raw))
    with pytest.raises(WzjsError, match='exceeds payload'):
        decode_wzjs(raw)
