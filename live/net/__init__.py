"""live.net (L-006, stage L4 v0): phone camera -> server -> map back on the phone, with latency measured per leg.

See ``live/net/README.md`` and ``live/net/PROTOCOL.md``.
"""

SCHEMA = "live-net/0.1"
PROTOCOL = "patchwork-live-net"
PROTOCOL_VERSION = "0.2"  # L-010: options, video / images as a source, result files, GET /api/server
ACCEPTED_VERSIONS = ("0.1", "0.2")  # what a client may speak: 0.2 only adds to 0.1
